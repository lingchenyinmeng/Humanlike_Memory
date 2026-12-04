"""知识库频率：反复出现会催学习；学一次把握就涨。"""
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


class TestKnowledgeFrequency(unittest.TestCase):
    def test_bump_and_needing_study(self):
        from Humanlike_Memory.core.store import MemoryStore

        async def run():
            p = os.path.join(tempfile.gettempdir(), "kb_freq.db")
            if os.path.exists(p):
                os.remove(p)
            s = MemoryStore(p, {})
            await s.initialize()
            kid = await s.add_knowledge(
                "量子纠缠是什么：还没搞明白", category="subject", confidence=0.3
            )
            await s.add_knowledge("猫喜欢纸箱：封闭空间有安全感", category="subject", confidence=0.9)
            for _ in range(3):
                await s.bump_knowledge_mention([kid])
            hits = await s.knowledge_needing_study(min_mention=3, max_conf=0.65)
            self.assertEqual(len(hits), 1)
            self.assertIn("量子纠缠", hits[0]["content"])
            self.assertEqual(int(hits[0]["mention_count"]), 3)

            await s.set_knowledge_confidence(kid, 0.85, depth=2)
            hits2 = await s.knowledge_needing_study(min_mention=3, max_conf=0.65)
            self.assertEqual(hits2, [])
            rows = await s.recent_knowledge(5)
            row = [r for r in rows if r["id"] == kid][0]
            self.assertGreaterEqual(float(row["confidence"]), 0.85)
            self.assertEqual(int(row["depth"]), 2)
            os.remove(p)

        asyncio.run(run())

    def test_needing_study_threshold(self):
        from Humanlike_Memory.core.store import MemoryStore

        async def run():
            p = os.path.join(tempfile.gettempdir(), "kb_freq2.db")
            if os.path.exists(p):
                os.remove(p)
            s = MemoryStore(p, {})
            await s.initialize()
            kid = await s.add_knowledge("某概念：不清楚", confidence=0.4)
            await s.bump_knowledge_mention([kid])  # 只出现 1 次
            self.assertEqual(await s.knowledge_needing_study(min_mention=3), [])
            os.remove(p)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
