"""知识库：学科知识 / 某人的习惯性格，跟事件记忆分开存。"""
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


class TestKnowledgeStore(unittest.TestCase):
    def test_add_and_search(self):
        from Humanlike_Memory.core.store import MemoryStore

        async def run():
            tmp = os.path.join(tempfile.gettempdir(), "hlm_knowledge_test.db")
            if os.path.exists(tmp):
                os.remove(tmp)
            store = MemoryStore(tmp, {})
            await store.initialize()

            await store.add_knowledge(
                "猫喜欢纸箱是因为封闭空间有安全感", category="subject", subject="猫"
            )
            await store.add_knowledge(
                "主人熬夜时会先喝一杯热水", category="person", subject="主人"
            )
            self.assertEqual(await store.knowledge_count(), 2)

            hits = await store.search_knowledge("纸箱", limit=2)
            self.assertTrue(hits)
            self.assertIn("纸箱", hits[0]["content"])

            hits2 = await store.search_knowledge("主人 熬夜", limit=2)
            self.assertTrue(any("热水" in h["content"] for h in hits2))

            # 有关键词但搜不到 → 不返回，别把无关知识糊上去
            hits3 = await store.search_knowledge("量子力学", limit=1)
            self.assertEqual(hits3, [])
            # 空查询 → 退回最近用过的
            recent = await store.search_knowledge("", limit=2)
            self.assertEqual(len(recent), 2)

            await store.touch_knowledge([int(hits[0]["id"])])
            again = await store.search_knowledge("纸箱", limit=2)
            self.assertGreaterEqual(int(again[0].get("use_count") or 0), 1)
            os.remove(tmp)

        asyncio.run(run())

    def test_format_block(self):
        from Humanlike_Memory.main import LingguangMemory

        p = LingguangMemory.__new__(LingguangMemory)
        p.conf = {"knowledge_inject_chars": 120}
        block = p._format_knowledge(
            [
                {"content": "猫喜欢纸箱", "category": "subject", "subject": "猫"},
                {"content": "熬夜时会先喝一杯热水", "category": "person", "subject": "主人"},
            ]
        )
        self.assertIn("[你知道的]", block)
        self.assertIn("主人·", block)
        self.assertTrue(block.strip())

    def test_format_empty(self):
        from Humanlike_Memory.main import LingguangMemory

        p = LingguangMemory.__new__(LingguangMemory)
        p.conf = {}
        self.assertEqual(p._format_knowledge([]), "")


if __name__ == "__main__":
    unittest.main()
