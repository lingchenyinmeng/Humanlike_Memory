"""活化自省：突然想起 → 她说了一句话 → 下一轮让她知道那是自己的记忆。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)


class TestSparkLog(unittest.TestCase):
    def test_flow(self):
        from Humanlike_Memory.core.store import MemoryStore

        async def run():
            path = os.path.join(tempfile.gettempdir(), "spark_log_t.db")
            if os.path.exists(path):
                os.remove(path)
            s = MemoryStore(path, {})
            await s.initialize()

            await s.log_spark("sess-1", 42, "他答应周末带我去唱歌")
            # 她还没说话 → 没得提示
            self.assertIsNone(await s.latest_spark_note("sess-1"))
            # 她回了话
            await s.attach_spark_said("sess-1", "你上次说周末带我去唱歌还算数吗")
            note = await s.latest_spark_note("sess-1")
            self.assertIsNotNone(note)
            self.assertEqual(note["atom_id"], 42)
            self.assertIn("唱歌", note["said"])
            # 提示过一次就不再来
            await s.mark_spark_noted(int(note["id"]))
            self.assertIsNone(await s.latest_spark_note("sess-1"))
            # 别的会话不受影响
            self.assertIsNone(await s.latest_spark_note("sess-2"))
            os.remove(path)

        asyncio.run(run())


class TestSparkRelated(unittest.TestCase):
    def test_related(self):
        from Humanlike_Memory.core import activation

        self.assertTrue(
            activation.spark_related("你上次说周末带我去唱歌还算数吗", "他答应周末带我去唱歌")
        )
        self.assertFalse(
            activation.spark_related("这是什么意思", "他答应周末带我去唱歌")
        )

    def test_note_text(self):
        from Humanlike_Memory.core import activation

        text = activation.spark_note_text("你上次说周末带我去唱歌", "他答应周末带我去唱歌")
        self.assertIn("你上一条说的", text)
        self.assertIn("突然想起", text)
        self.assertIn("你自己的记忆", text)
        self.assertEqual(activation.spark_note_text("x", ""), "")


if __name__ == "__main__":
    unittest.main()
