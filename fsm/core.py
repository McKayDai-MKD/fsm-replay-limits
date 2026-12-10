"""最小状态机 + 可序列化存档。零第三方依赖，Python 3.9+。

这个模块存在的理由：证明「状态机可回放」这个承诺，在结构改变时会断在哪。

设计上刻意保持最小：
- 状态机只有 状态 / 转移 / 守卫，没有 DAG、没有并发、没有重试
- 存档是纯 JSON，能落到任何地方
- 恢复只依赖存档本身，不依赖内存里的任何东西

这不是要给谁用的库，是要拿来被打破的实验台。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional


class TransitionError(Exception):
    """非法转移：当前状态不存在这条边。"""


class CheckpointError(Exception):
    """存档无法恢复到当前结构。"""


@dataclass
class Transition:
    src: str
    dst: str
    action: str
    # 守卫：返回 True 才允许走。None 表示无守卫。
    guard: Optional[Callable[[dict], bool]] = None

    def to_dict(self) -> dict:
        # guard 是函数，不能序列化——存档里只记转移的名字，不记函数
        return {"src": self.src, "dst": self.dst, "action": self.action}


@dataclass
class Snapshot:
    """一次存档。这是恢复所需的全部信息。"""

    run_id: str
    version: str
    state: str
    data: Dict[str, Any]
    history: List[Dict[str, Any]]
    created_at: str

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "Snapshot":
        obj = json.loads(raw)
        return cls(**obj)


class Machine:
    """最小状态机。

    用 dict 定义结构和数据快照：
        m = Machine(initial="plan", terminal={"done"})
        m.add("plan", "build", "write")      # plan --write--> build
        m.add("build", "done", "test")
    """

    def __init__(self, initial: str, terminal: Optional[set] = None, version: str = "1"):
        self.initial = initial
        self.terminal = terminal or set()
        self.version = version
        self._edges: Dict[tuple, Transition] = {}
        self.state = initial
        self.data: Dict[str, Any] = {}
        self.history: List[Dict[str, Any]] = []

    # ---------------- 结构 ----------------
    def add(self, src: str, dst: str, action: str,
            guard: Optional[Callable[[dict], bool]] = None) -> "Machine":
        self._edges[(src, action)] = Transition(src, dst, action, guard)
        return self

    def actions_in(self, state: Optional[str] = None) -> List[str]:
        st = state if state is not None else self.state
        return [a for (s, a) in self._edges if s == st]

    # ---------------- 执行 ----------------
    def step(self, action: str, **payload) -> str:
        key = (self.state, action)
        tr = self._edges.get(key)
        if tr is None:
            raise TransitionError(
                f"状态 {self.state!r} 不允许动作 {action!r}；"
                f"该状态允许：{self.actions_in() or '无（终态或死胡同）'}"
            )
        if tr.guard is not None and not tr.guard({**self.data, **payload}):
            raise TransitionError(f"守卫拒绝：{self.state} --{action}--> {tr.dst}")

        self.history.append({
            "seq": len(self.history),
            "from": self.state,
            "action": action,
            "to": tr.dst,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        self.state = tr.dst
        self.data.update(payload)
        return self.state

    def is_terminal(self) -> bool:
        return self.state in self.terminal

    # ---------------- 存档 ----------------
    def snapshot(self, run_id: Optional[str] = None) -> Snapshot:
        return Snapshot(
            run_id=run_id or str(uuid.uuid4()),
            version=self.version,
            state=self.state,
            data=dict(self.data),
            history=list(self.history),
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )

    def restore(self, snap: Snapshot, strict: bool = True) -> "Machine":
        """把存档恢复到本机。

        strict=True 时，结构对不上就抛 CheckpointError。
        strict=False 时，尽力恢复但**会静默丢弃**——这正是要演示的危险行为。
        """
        # 校验 1：存档里的 state 在当前结构里存在吗
        known_states = {self.initial} | {s for (s, _) in self._edges} | {d.dst for d in self._edges.values()}
        if snap.state not in known_states:
            msg = (f"存档停在 {snap.state!r}，但当前状态机没有这个状态。"
                   f"已知状态：{sorted(known_states)}")
            if strict:
                raise CheckpointError(msg)

        # 校验 2：存档里下一步要走的边，在当前结构里还在吗
        if snap.history:
            last = snap.history[-1]
            if (last["from"], last["action"]) not in self._edges:
                msg = (f"存档的最后一次转移 {last['from']}--{last['action']}--> 在当前结构里不存在。"
                       f"很可能是节点被重命名或删除了。")
                if strict:
                    raise CheckpointError(msg)

        self.state = snap.state if snap.state in known_states else self.initial
        self.data = dict(snap.data)
        self.history = list(snap.history)
        return self


def load_profile(raw: str) -> Dict[str, Any]:
    """读取存档 JSON 为一个可读的摘要，供实验比对用。"""
    snap = Snapshot.from_json(raw)
    return {
        "run_id": snap.run_id,
        "version": snap.version,
        "state": snap.state,
        "keys": sorted(snap.data.keys()),
        "data": snap.data,
        "steps": len(snap.history),
    }
