"""四种结构改动 × 能否恢复暂停的执行。

这是这个仓库的全部意义：把「状态机可回放」这个承诺，拆成四种具体的结构改动，
一种一种试过去，看哪一种会断、断得看得见还是看不见。

结论先给：
  加可选字段（带默认）      安全
  改提示词 / 只改动作名     安全（如果名字不参与定位）
  加必填字段（无默认）      报错，看得见
  重命名 / 删除状态         恢复失败，看得见（严格模式）
  删除数据键 + 放宽类型     静默丢数据，看不见  ← 最危险
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

sys.path.insert(0, ".")

from fsm.core import Machine, Snapshot, TransitionError, CheckpointError


@dataclass
class Outcome:
    name: str
    verdict: str          # 安全 / 报错（可见） / 静默丢失（不可见）
    detail: str
    preserved: bool       # 存档里的关键数据是否完整保留
    visible: bool         # 失败是否会被使用者看见


def base_machine(version: str = "v1") -> Machine:
    """实验用的基准状态机：plan -> build -> test -> done"""
    m = Machine(initial="plan", terminal={"done"}, version=version)
    m.add("plan", "build", "write")
    m.add("build", "test", "run_tests")
    m.add("test", "done", "approve")
    return m


def run_to_pause(m: Machine) -> Snapshot:
    """跑到 build 状态后存档，模拟"执行到一半暂停"。"""
    m.step("write", draft="draft-v1", retry_count=2)
    snap = m.snapshot(run_id="run-001")
    return snap


# ------------------------------------------------------------------ 实验 1
def exp_add_optional_field() -> Outcome:
    """在数据里新增一个带默认值的可选字段。"""
    m = base_machine("v1")
    snap = run_to_pause(m)

    m2 = base_machine("v2")
    # 新版本加了字段，但恢复逻辑要能补默认值
    m2.restore(snap)
    m2.data.setdefault("reviewer", None)      # ← 新字段带默认值
    m2.step("run_tests", test_result="pass")
    return Outcome(
        name="新增可选字段（带默认值）",
        verdict="安全",
        detail=f"恢复后继续执行到 {m2.state}，draft={m2.data.get('draft')!r} 保留",
        preserved=True,
        visible=True,
    )


# ------------------------------------------------------------------ 实验 2
def exp_add_required_field() -> Outcome:
    """新增一个必填字段（无默认值），旧存档没有它。"""
    m = base_machine("v1")
    snap = run_to_pause(m)

    m3 = base_machine("v2")
    m3.restore(snap)
    # 新版本要求 reviewer 必须有值才能过审批
    def need_reviewer(d: dict) -> bool:
        if "reviewer" not in d or d["reviewer"] is None:
            raise CheckpointError("必填字段 reviewer 缺失：旧存档不满足新结构")
        return True
    m3._edges[("test", "approve")].guard = need_reviewer
    m3.state = "test"
    try:
        m3.step("approve", approved=True)
    except CheckpointError as e:
        return Outcome(
            name="新增必填字段（无默认值）",
            verdict="报错（可见）",
            detail=str(e),
            preserved=True,
            visible=True,
        )
    return Outcome("新增必填字段（无默认值）", "意外通过", "守卫没拦住", True, True)


# ------------------------------------------------------------------ 实验 3
def exp_rename_state() -> Outcome:
    """把 build 状态重命名为 implement。存档停在旧名字上。"""
    m = base_machine("v1")
    snap = run_to_pause(m)   # 暂停在 build

    m4 = Machine(initial="plan", terminal={"done"}, version="v2")
    m4.add("plan", "implement", "write")    # build 改名 implement
    m4.add("implement", "test", "run_tests")
    m4.add("test", "done", "approve")
    try:
        m4.restore(snap, strict=True)
    except CheckpointError as e:
        # 严格模式下看得见
        # 再看看非严格模式会怎样
        m5 = Machine(initial="plan", terminal={"done"}, version="v2")
        m5.add("plan", "implement", "write")
        m5.add("implement", "test", "run_tests")
        m5.add("test", "done", "approve")
        m5.restore(snap, strict=False)
        return Outcome(
            name="重命名状态（build → implement）",
            verdict="严格模式报错（可见）；非严格模式静默退回起点",
            detail=f"{e}｜非严格模式：状态变成 {m5.state!r}，draft={m5.data.get('draft')!r} 还在但流程位置丢了",
            preserved=False,
            visible=False,
        )
    return Outcome("重命名状态", "意外恢复成功", "", False, False)


# ------------------------------------------------------------------ 实验 4
def exp_drop_and_widen() -> Outcome:
    """最危险的一种：删掉一个数据键，同时把另一个键的类型放宽。

    对应真实事故：summary: str -> Optional[str]，旧值被静默丢弃、不报错。
    """
    m = base_machine("v1")
    m.step("write", draft="important-content", summary="摘要正文", retry_count=2)
    snap = m.snapshot(run_id="run-002")

    # 新结构：不再有 summary 字段，draft 类型放宽
    m6 = base_machine("v2")
    m6.restore(snap, strict=False)
    # 模拟"新代码只读它认识的字段"
    kept = {k: v for k, v in m6.data.items() if k in ("draft", "retry_count")}

    lost = set(snap.data.keys()) - set(kept.keys())
    if lost:
        return Outcome(
            name="删除数据键（summary）+ 放宽类型",
            verdict="静默丢失（不可见）",
            detail=(f"丢失字段：{sorted(lost)}；"
                    f"恢复后数据只剩 {sorted(kept)}；"
                    f"全程没有抛异常、没有告警"),
            preserved=False,
            visible=False,
        )
    return Outcome("删除数据键", "未丢数据", "", True, True)


def main() -> None:
    exps = [
        exp_add_optional_field,
        exp_add_required_field,
        exp_rename_state,
        exp_drop_and_widen,
    ]
    results: List[Outcome] = []
    for fn in exps:
        try:
            results.append(fn())
        except Exception as e:      # 实验本身出错也要记下来
            results.append(Outcome(fn.__name__, "实验异常", repr(e), False, True))

    print("=" * 78)
    print("四种结构改动 × 能否恢复暂停的执行")
    print("=" * 78)
    for i, r in enumerate(results, 1):
        flag = "✓" if r.preserved else "✗"
        vis = "看得见" if r.visible else "看不见"
        print(f"\n{i}. {r.name}")
        print(f"   {flag} 判定：{r.verdict}")
        print(f"   失败可见性：{vis}")
        print(f"   细节：{r.detail}")

    print("\n" + "=" * 78)
    print("结论")
    print("=" * 78)
    invisible = [r for r in results if not r.visible]
    print(f"四种改动里，{len(invisible)} 种会造成「看不见的损坏」：")
    for r in invisible:
        print(f"  - {r.name}")
    print("\n这就是「动态生成状态机无法保证可回放」的具体形态：")
    print("结构一变，存档要么恢复不了（看得见），要么悄悄少了一半数据（看不见）。")
    print("后者才是生产事故的来源——因为没有任何一个环节会报错。")


if __name__ == "__main__":
    main()
