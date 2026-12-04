"""「我不知道」：记下来、列出来、学会了标掉。"""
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


def _store(path):
    from Humanlike_Memory.core.store import MemoryStore

    return MemoryStore(path, {})


class TestUnknownStore(unittest.TestCase):
    def test_record_bumps(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "unk_t1.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            await s.record_unknown("量子纠缠", source="asked")
            await s.record_unknown("量子纠缠", source="asked")
            rows = await s.list_unknowns(limit=10)
            self.assertEqual(len(rows), 1)
            self.assertEqual(int(rows[0]["asked_count"]), 2)
            os.remove(p)

        asyncio.run(run())

    def test_resolve_and_delete(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "unk_t2.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            await s.record_unknown("量子纠缠")
            self.assertTrue(await s.resolve_unknown("量子纠缠"))
            self.assertEqual(await s.list_unknowns(limit=10), [])
            self.assertEqual(await s.unknown_count("resolved"), 1)
            self.assertTrue(await s.delete_unknown("量子纠缠"))
            os.remove(p)

        asyncio.run(run())

    def test_empty_topic(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "unk_t3.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            self.assertEqual(await s.record_unknown("   "), 0)
            os.remove(p)

        asyncio.run(run())

    def test_format_block(self):
        from Humanlike_Memory.main import LingguangMemory

        m = LingguangMemory.__new__(LingguangMemory)
        m.conf = {}
        block = m._format_unknowns(
            [{"topic": "量子纠缠", "asked_count": 3}, {"topic": "黑洞", "asked_count": 2}]
        )
        self.assertIn("[我拿不准的]", block)
        self.assertIn("被问过 3 次", block)
        self.assertIn("别编", block)
        self.assertEqual(m._format_unknowns([]), "")


if __name__ == "__main__":
    unittest.main()
