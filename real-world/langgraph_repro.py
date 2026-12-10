"""用真实 LangGraph 复现同一组现象。

存在的原因：自研的最小状态机只能证明「原理上会这样」，
反驳者会说"你自己造的当然会丢"。这里用 LangGraph 官方实现跑一遍，
看结论是否一致——**不一致就说明其中一边的模型不对，必须查清。**

★ 依赖：langgraph（可选，不是核心仓库的依赖）
    pip install langgraph

★ 重要：本文件记录了一次实测与官方文档的出入，见 exp_node_rename() 的注释。

三个实验：
  1. 基准：正常暂停 → 正常恢复（证明环境与恢复方式是对的）
  2. 删字段：看旧值是否被静默丢弃
  3. 重命名节点：★ 官方文档说"无法恢复"，实测是"恢复成功但审批被跳过"

关键 API 事实（踩过才知道）：
  恢复中断必须用 Command(resume=...)。
  用 invoke(None, cfg) 不会续跑中断点，而是直接结束——这个坑会让人误以为
  "节点被跳过了"，从而得出错误结论。本文件第一版就踩了这个坑。
"""

from __future__ import annotations

import importlib.util
import sys
from typing import TypedDict


def _have_langgraph() -> bool:
    return importlib.util.find_spec("langgraph") is not None


if not _have_langgraph():
    print("未安装 langgraph，跳过真实框架复现。")
    print("    pip install langgraph")
    print("主实验（experiments/four_changes.py）不依赖它，结论已独立成立。")
    sys.exit(0)

from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.types import Command, interrupt  # noqa: E402


class State(TypedDict, total=False):
    draft: str
    summary: str
    retry_count: int
    status: str
    trail: list


def node_write(state: State) -> State:
    return {"draft": "important-content", "summary": "摘要正文",
            "retry_count": 2, "status": "built", "trail": ["write"]}


def node_approval(state: State) -> State:
    """人工审批点。在这里中断，制造一个"暂停中、等审批"的线程。"""
    decision = interrupt({"ask": "是否批准这次改动？", "draft": state.get("draft")})
    return {"status": f"approved:{decision}",
            "trail": (state.get("trail") or []) + ["approval"]}


def build(approval_node_name: str = "approval", saver=None):
    """结构固定的图，只有审批节点的名字可改——用来做重命名实验。"""
    g = StateGraph(State)
    g.add_node("write", node_write)
    g.add_node(approval_node_name, node_approval)
    g.add_edge(START, "write")
    g.add_edge("write", approval_node_name)
    g.add_edge(approval_node_name, END)
    return g.compile(checkpointer=saver or MemorySaver())


def exp_baseline():
    """先证明：暂停 → 用 Command(resume) 恢复 这条链本身是通的。"""
    app = build()
    cfg = {"configurable": {"thread_id": "baseline"}}
    app.invoke({}, cfg)
    snap = app.get_state(cfg)
    assert snap.next, "基准实验失败：图没有真的暂停，后面结论不成立"
    out = app.invoke(Command(resume="yes"), cfg)
    ok = "approval" in (out.get("trail") or [])
    print(f"【基准】暂停于 next={snap.next}")
    print(f"        Command(resume) 恢复 → status={out.get('status')!r}, 审批执行={ok}")
    assert ok, "基准实验失败：恢复方式不对，后面的对照没有意义"
    print("        ✓ 暂停/恢复链与恢复方式均正确，基准成立\n")


def exp_schema_change():
    """把 summary 从 schema 里去掉，看旧检查点的值会不会被静默丢弃。"""
    app = build()
    cfg = {"configurable": {"thread_id": "schema"}}
    app.invoke({}, cfg)
    old_values = dict(app.get_state(cfg).values)
    print("【删字段前】检查点数据：", sorted(old_values.keys()))

    class StateV2(TypedDict, total=False):
        draft: str
        retry_count: int
        status: str
        trail: list

    def node_read(state: StateV2) -> StateV2:
        return {"status": "read-v2"}

    g2 = StateGraph(StateV2)
    g2.add_node("read", node_read)
    g2.add_edge(START, "read")
    g2.add_edge("read", END)
    app2 = g2.compile(checkpointer=MemorySaver())
    result = app2.invoke(old_values, {"configurable": {"thread_id": "schema-v2"}})

    lost = sorted(set(old_values.keys()) - set(result.keys()))
    print("【删字段后】新图看到：", sorted(result.keys()))
    if lost:
        print(f"       ⚠ 丢失 {lost}，全程无异常、无 warning → 静默丢失")
    else:
        print("       未丢字段")
    print()
    return lost


def exp_node_rename():
    """★ 本次最关键的一个实验，结论与官方文档不一致。

    官方文档（LangChain《向后兼容性》）的说法：
        「在线程暂停或即将进入某个节点时重命名或删除该节点……
          在恢复时，LangGraph 无法通过保存的名称找到该节点，从而导致运行失败。」

    LangGraph 1.2.25 实测（2026-12-10）：
        控制组（节点名不变）→ 恢复成功，审批执行，status='approved:yes'
        实验组（approval 改名 review）→ **恢复也成功**，但审批从未执行，
                                        status 停在 'built'，没有任何报错

    也就是说：不是"无法恢复"，是"**恢复成功但静默跳过了审批**"。
    后者比前者严重——人工审批这一关被绕过，而系统认为一切正常。
    """
    print("【重命名节点】对照实验：同一份暂停存档，只改 v2 的节点名")
    results = {}
    for label, v2name, tid in [
        ("控制组：v2 保留 approval", "approval", "rn-control"),
        ("实验组：v2 改名 review", "review", "rn-rename"),
    ]:
        a1 = build("approval")
        cfg = {"configurable": {"thread_id": tid}}
        a1.invoke({}, cfg)
        paused = a1.get_state(cfg).next

        a2 = build(v2name)
        a2.checkpointer = a1.checkpointer      # 共用同一份存档，模拟部署新版后恢复旧线程
        try:
            out = a2.invoke(Command(resume="yes"), cfg)
            ran = "approval" in (out.get("trail") or [])
            results[v2name] = {"ok": True, "ran": ran, "status": out.get("status")}
            print(f"       {label:<26} 暂停于 {paused} → 恢复成功，"
                  f"审批执行={ran}，status={out.get('status')!r}")
        except Exception as e:
            results[v2name] = {"ok": False, "err": f"{type(e).__name__}: {e}"}
            print(f"       {label:<26} 暂停于 {paused} → 恢复失败 "
                  f"{type(e).__name__}: {str(e)[:90]}")
    print()
    return results


def main():
    print("=" * 78)
    print("LangGraph 真实框架复现（A2 附件）")
    print("=" * 78)
    exp_baseline()
    lost = exp_schema_change()
    rn = exp_node_rename()

    print("=" * 78)
    print("与自研实验的对照")
    print("=" * 78)
    print(f"  删字段 → {'静默丢失，两边一致 ✓' if lost else '未丢，与自研实验不一致 ✗'}")

    ctrl = rn.get("approval", {})
    exp = rn.get("review", {})
    if exp.get("ok") and ctrl.get("ran") and not exp.get("ran"):
        print("  重命名节点 → 两边都是「不报错地丢失执行」，但形态不同：")
        print("       自研实验：恢复失败或退回起点")
        print("       LangGraph：恢复成功，但审批被静默跳过（比报错更危险）")
        print("\n  ★ 这一条与官方文档表述不一致。文档说「无法恢复」，")
        print("    实测是「恢复成功但跳过节点」。写进文章时必须以实测为准，")
        print("    并注明框架版本（langgraph 1.2.25 / 2026-12-10）。")
    elif exp.get("ok") and exp.get("ran"):
        print("  重命名节点 → LangGraph 正确处理了，与自研实验不一致，需复核")
    else:
        print(f"  重命名节点 → 恢复失败：{exp.get('err')}")

    print("\n结论只在两边一致时才成立；不一致就说明其中一边的模型不对。")


if __name__ == "__main__":
    main()
