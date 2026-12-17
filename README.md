# 状态机的存档到底能撑住多少次改动

[![tests](https://github.com/McKayDai-MKD/fsm-replay-limits/actions/workflows/tests.yml/badge.svg)](https://github.com/McKayDai-MKD/fsm-replay-limits/actions/workflows/tests.yml) [![Python](https://img.shields.io/badge/python-3.9%20%7C%203.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](https://github.com/McKayDai-MKD/fsm-replay-limits/blob/main/pyproject.toml) [![dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](https://github.com/McKayDai-MKD/fsm-replay-limits) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/McKayDai-MKD/fsm-replay-limits/blob/main/LICENSE)

一个**实验仓库**，不是库。

它要回答一个问题：把执行流程做成可序列化的状态机之后，代码改版时，暂停中的任务还能不能恢复。

结论先给：

| 改动类型 | 结果 | 失败看得见吗 |
|---|---|---|
| 加可选字段（带默认值） | 安全 | — |
| 加必填字段（无默认值） | 报错 | ✅ 看得见 |
| **重命名 / 删除节点** | **恢复成功，但该节点被静默跳过** | ❌ **看不见** |
| **删除数据字段** | **旧值被静默丢弃** | ❌ **看不见** |

**最后两行才是重点。** 它们不是报错，是静默的——系统认为一切正常。

## 为什么值得单独做个仓库

「状态机可以暂停和恢复」是个很常见的承诺。几乎所有 Orchesrator 都这么写。

但很少有人告诉你：**这个承诺的有效期是「你的代码结构不变」。** 一旦改版，存档就未必对得上。

尤其是这两种情况：

**一、人工审批被绕过**

流程在「等审批」处暂停。第二天把审批节点改了个名字（比如 `approval` → `review`）再发布。

恢复时不会报错，流程会**直接结束**，审批这一步从来没执行过。

**二、数据静默丢失**

状态里有个 `summary` 字段。新版本觉得它可以为空，把类型从 `str` 改成 `Optional[str]`。

旧存档里的 `summary` 值就这样没了，**没有异常、没有 warning**。有人为了查这个，翻了好几天代码，一直以为是模型幻觉。

## 怎么跑

```bash
# 主实验：零依赖，只用标准库
python experiments/four_changes.py

# 单测
python -m unittest discover -s tests -v

# 真实框架复现（可选，需要 langgraph）
pip install langgraph
python real-world/langgraph_repro.py
```

主实验不依赖任何第三方库。`real-world/` 是可选的补充，用来证明结论不是自研实现的缺陷。

## 结构

```
fsm/core.py                     最小状态机 + JSON 存档（约 170 行，零依赖）
experiments/four_changes.py     四种结构改动，逐个试过去
real-world/langgraph_repro.py   用真实 LangGraph 复现同一现象
tests/test_core.py              12 个行为测试
```

## 一个与官方文档不一致的实测结果

LangChain 官方文档在讲向后兼容时写的是：

> 在线程暂停或即将进入某个节点时重命名或删除该节点……在恢复时，LangGraph 无法通过保存的名称找到该节点，**从而导致运行失败**。

但在 **LangGraph 1.2.25（2026-12-10 实测）** 上，真实行为是：

| 场景 | 恢复 | 审批执行 | 结果状态 |
|---|---|---|---|
| 控制组：v2 节点名不变 | 成功 | ✅ | `approved:yes` |
| 实验组：v2 把 `approval` 改名 `review` | **也成功** | ❌ | `built` |

**不是「无法恢复」，是「恢复成功但跳过了那个节点」。**

这个差别很关键：报错至少你会去查；静默跳过，你什么都不知道。

> 复现方式见 `real-world/langgraph_repro.py` 的 `exp_node_rename()`。
> 该实验带控制组，先证明恢复方式本身正确，再看差异。

## 踩过的坑（写下来省别人时间）

**恢复中断必须用 `Command(resume=...)`。**

第一版实验用了 `app.invoke(None, cfg)`，结果控制组和实验组都显示「审批没执行」——
看起来像是发现了新 bug，实际上是**恢复方式本身就不对**，图根本没从断点续跑，而是直接结束了。

**教训**：任何「行为异常」的复现，必须先有一个**控制组证明环境是对的**。
否则你测到的是自己的错误，不是别人的问题。

## 这个仓库主张什么

1. **可回放的承诺有前提**：结构必须稳定。动态生成流程的系统，要额外解决「结构变了怎么迁移」。
2. **静默损坏比报错危险**：设计存档时，宁可 fail loud，不要 fail silent。
3. **版本戳是必需品**：存档里必须自带 schema 版本，恢复时先比对再决定迁移还是拒绝。

## 它不主张什么

- 不是「状态机不好」。状态机仍是目前最可靠的流程约束方式。
- 不是「用 LangGraph 有风险」。上面那个问题在自研实现里同样存在，是**按结构定位存档**这个做法的共性限制。
- 不是一个能拿去用的库。要用完整功能请参考 statepilot、Statewright 这类项目。

## 同系列仓库

每个仓库的主张各不相同，但共同的前提是：把决定权交给模型之前，先想清楚出了事谁负责。

这一组仓库在回答同一件事：**智能体把多少决定权交出去，责任怎么跟上。** 每个仓库只管其中一段，可以单独使用。

| 仓库 | 管哪一段 |
|---|---|
| [`agent-pitfalls`](https://github.com/McKayDai-MKD/agent-pitfalls) | 一定会撞上的故障集：结构化输出、截断、容量预估、并发诊断、状态恢复 |
| [`agent-permission-guard`](https://github.com/McKayDai-MKD/agent-permission-guard) | 流程边界：模型想出来的流程能不能执行（许可校验） |
| [`goal-loop-budget`](https://github.com/McKayDai-MKD/goal-loop-budget) | 什么时候停下来问人：达标循环与预算 |
| [`fsm-replay-limits`](https://github.com/McKayDai-MKD/fsm-replay-limits)（本仓库） | 存档能撑住多少次改动：状态机存档与回放 |
| [`rag-cited`](https://github.com/McKayDai-MKD/rag-cited) | 答案的责任：说得对不对、出处在哪、不知道就说不知道 |
| [`copilot-mcp`](https://github.com/McKayDai-MKD/copilot-mcp) | 数据边界：一次工具调用能看到什么 |

## 许可

MIT

## 适用范围与限制

- **这是实验仓库，不是库。** 请勿 `pip install` 后当依赖用——它没有稳定 API。
- 结论来自四类改动的对照实验（加可选字段 / 加必填字段 / 重命名状态 / 删除数据键），**不是对任意状态机框架的普查**。换个框架，结论可能不同。
- 关于 LangGraph 1.2.25「重命名节点后静默跳过」那条，复现代码在 `real-world/langgraph_repro.py`，需要自装 LangGraph 才能跑（CI 不跑这一条）。
- 沙箱 Python 3.9–3.13 已在 CI 验证；更早版本未测。
