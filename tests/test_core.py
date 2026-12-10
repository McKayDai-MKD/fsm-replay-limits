"""核心状态机的行为测试。零依赖，python -m pytest 或直接 python 跑都行。

这里只测「状态机本身对不对」，不测实验结论——实验结论由 experiments/ 下的脚本产出，
因为那些结论依赖具体场景，不是通用的对错。
"""

from __future__ import annotations

import json
import sys
import unittest

sys.path.insert(0, ".")

from fsm.core import CheckpointError, Machine, Snapshot, TransitionError


class TestTransitions(unittest.TestCase):
    def make(self) -> Machine:
        m = Machine(initial="plan", terminal={"done"})
        m.add("plan", "build", "write")
        m.add("build", "done", "test")
        return m

    def test_normal_path(self):
        m = self.make()
        self.assertEqual(m.step("write"), "build")
        self.assertEqual(m.step("test"), "done")
        self.assertTrue(m.is_terminal())

    def test_illegal_action_raises(self):
        m = self.make()
        with self.assertRaises(TransitionError):
            m.step("test")          # plan 状态不能直接 test

    def test_error_message_lists_allowed(self):
        """报错必须告诉调用方「现在能做什么」，否则排查等于猜。"""
        m = self.make()
        try:
            m.step("nope")
        except TransitionError as e:
            self.assertIn("write", str(e))
        else:
            self.fail("应当抛出 TransitionError")

    def test_guard_blocks(self):
        m = Machine(initial="a", terminal={"b"})
        m.add("a", "b", "go", guard=lambda d: d.get("ok") is True)
        with self.assertRaises(TransitionError):
            m.step("go", ok=False)
        self.assertEqual(m.state, "a")          # 守卫拒绝后状态不变
        self.assertEqual(m.step("go", ok=True), "b")

    def test_terminal_has_no_actions(self):
        m = self.make()
        m.step("write"); m.step("test")
        self.assertEqual(m.actions_in(), [])
        with self.assertRaises(TransitionError):
            m.step("write")


class TestSnapshot(unittest.TestCase):
    def make(self) -> Machine:
        m = Machine(initial="plan", terminal={"done"}, version="v1")
        m.add("plan", "build", "write")
        m.add("build", "done", "test")
        return m

    def test_roundtrip(self):
        m = self.make()
        m.step("write", draft="x", n=1)
        raw = m.snapshot(run_id="r1").to_json()
        snap = Snapshot.from_json(raw)
        self.assertEqual(snap.state, "build")
        self.assertEqual(snap.data["draft"], "x")
        self.assertEqual(snap.run_id, "r1")

    def test_json_is_stable(self):
        """同样的存档序列化两次必须字节相同，否则无法做比对/去重。"""
        m = self.make()
        m.step("write", b=2, a=1)
        a = m.snapshot(run_id="same").to_json()
        b = m.snapshot(run_id="same").to_json()
        self.assertEqual(a, b)
        # 键按 sort_keys 输出
        self.assertLess(a.index('"a"'), a.index('"b"'))

    def test_restore_same_structure(self):
        m = self.make()
        m.step("write", draft="x")
        snap = m.snapshot()
        m2 = self.make()
        m2.restore(snap)
        self.assertEqual(m2.state, "build")
        self.assertEqual(m2.data["draft"], "x")
        m2.step("test")
        self.assertTrue(m2.is_terminal())

    def test_restore_unknown_state_strict(self):
        m = self.make()
        m.step("write")
        snap = m.snapshot()
        snap.state = "ghost"                    # 新结构里没有这个状态
        m2 = self.make()
        with self.assertRaises(CheckpointError):
            m2.restore(snap, strict=True)

    def test_restore_unknown_state_lenient(self):
        m = self.make()
        m.step("write")
        snap = m.snapshot()
        snap.state = "ghost"
        m2 = self.make()
        m2.restore(snap, strict=False)          # 非严格：退回起点，不报错
        self.assertEqual(m2.state, "plan")      # ← 这就是「静默回退」

    def test_restore_missing_edge_strict(self):
        """存档最后一步的边在新结构里不存在（节点被改名）。"""
        m = self.make()
        m.step("write")
        snap = m.snapshot()

        m3 = Machine(initial="plan", terminal={"done"})
        m3.add("plan", "implement", "write")    # build 改名 implement
        m3.add("implement", "done", "test")
        with self.assertRaises(CheckpointError):
            m3.restore(snap, strict=True)

    def test_history_is_append_only(self):
        m = self.make()
        m.step("write")
        n1 = len(m.history)
        m.step("test")
        self.assertEqual(len(m.history), n1 + 1)
        self.assertEqual(m.history[-1]["action"], "test")
        self.assertEqual(m.history[-1]["seq"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
