"""人物卡：外号 / 别称 / 爱称 + 身份 + 习惯。"""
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


class TestPersonCards(unittest.TestCase):
    def test_upsert_merges_alias_and_habits(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "pc_t1.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            await s.upsert_person_card(
                "噩壤",
                aliases=[{"text": "噩宝", "kind": "爱称"}],
                relation="主人",
                habits={"作息": "七点上班"},
            )
            await s.upsert_person_card(
                "噩壤", aliases=["大鹅鹅"], habits={"饮食": "爱吃辣"}
            )
            card = await s.get_person_card("噩壤")
            names = [a["text"] for a in card["aliases"]]
            self.assertEqual(names, ["噩宝", "大鹅鹅"])
            self.assertEqual(card["aliases"][1]["kind"], "外号")
            self.assertEqual(card["relation"], "主人")
            self.assertIn("作息", card["habits"])
            self.assertIn("饮食", card["habits"])
            os.remove(p)

        asyncio.run(run())

    def test_match_by_alias(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "pc_t2.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            await s.upsert_person_card(
                "噩壤", aliases=[{"text": "噩宝", "kind": "爱称"}, {"text": "大鹅鹅", "kind": "外号"}]
            )
            hits = await s.match_person_cards("大鹅鹅今天上班吗")
            self.assertEqual([c["name"] for c in hits], ["噩壤"])
            self.assertEqual(await s.match_person_cards("无关的话"), [])
            os.remove(p)

        asyncio.run(run())

    def test_remove_alias(self):
        async def run():
            p = os.path.join(tempfile.gettempdir(), "pc_t3.db")
            if os.path.exists(p):
                os.remove(p)
            s = _store(p)
            await s.initialize()
            await s.upsert_person_card("A", aliases=["x", "y"])
            self.assertTrue(await s.remove_alias("A", "x"))
            card = await s.get_person_card("A")
            self.assertEqual([a["text"] for a in card["aliases"]], ["y"])
            os.remove(p)

        asyncio.run(run())

    def test_format_block(self):
        from Humanlike_Memory.main import LingguangMemory

        m = LingguangMemory.__new__(LingguangMemory)
        m.conf = {"person_cards_inject_chars": 200}
        block = m._format_person_cards(
            [
                {
                    "name": "噩壤",
                    "aliases": [
                        {"text": "噩宝", "kind": "爱称"},
                        {"text": "大鹅鹅", "kind": "外号"},
                    ],
                    "relation": "主人",
                    "habits": {"作息": "七点上班"},
                }
            ]
        )
        self.assertIn("[关于这些人]", block)
        self.assertIn("噩宝", block)
        self.assertIn("主人", block)
        self.assertEqual(m._format_person_cards([]), "")


if __name__ == "__main__":
    unittest.main()
