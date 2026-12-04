"""称谓归一 + 日期时效：记忆里的名字要变成人称，过期的日子别当成快到了。"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core import names  # noqa: E402
from astrbot_plugin_human_like_memory.core.activation import date_note, is_monthly, mentioned_date  # noqa: E402
from astrbot_plugin_human_like_memory.core.injector import format_atom, normalize_text  # noqa: E402
from astrbot_plugin_human_like_memory.core.models import Atom  # noqa: E402

NOW = datetime(2026, 12, 3, 13, 0, 0).timestamp()


def setUpModule():
    names.set_names(
        bot_names=["铃光", "小光"], owner_name="噩壤", owner_aliases=["噩壤"]
    )


class TestNormalize(unittest.TestCase):
    def test_private_owner_becomes_you(self):
        self.assertEqual(
            normalize_text("噩壤说铃光的生日是11月1日"),
            "你说我的生日是11月1日",
        )

    def test_group_owner_becomes_master(self):
        self.assertEqual(
            normalize_text("噩壤说铃光的生日是11月1日", is_group=True),
            "主人说我的生日是11月1日",
        )

    def test_bot_name_always_you(self):
        self.assertEqual(normalize_text("铃光答应了"), "我答应了")

    def test_master_word_in_private(self):
        self.assertEqual(normalize_text("主人说好"), "你说好")

    def test_empty(self):
        self.assertEqual(normalize_text(""), "")


class TestDateNote(unittest.TestCase):
    def test_past_with_future_words(self):
        note = date_note("噩壤说11月1日快到了还有三天", created_at=NOW - 34 * 86400, now=NOW)
        self.assertIn("已经过去", note)
        self.assertIn("别再当成快到了", note)

    def test_past_plain(self):
        note = date_note("生日是11月1日", created_at=NOW - 40 * 86400, now=NOW)
        self.assertIn("已经过去", note)

    def test_future(self):
        note = date_note("生日是12月20日", created_at=NOW, now=NOW)
        self.assertEqual(note, "（还有 17 天）")

    def test_today(self):
        note = date_note("生日是12月3日", created_at=NOW, now=NOW)
        self.assertEqual(note, "（就是今天）")

    def test_monthly(self):
        note = date_note("以后每个月给她过一次生日", created_at=NOW - 35 * 86400, now=NOW)
        self.assertIn("每月一次", note)

    def test_none_when_no_date(self):
        self.assertEqual(date_note("她说今天很困", created_at=NOW, now=NOW), "")

    def test_mentioned_date_uses_created_year(self):
        d = mentioned_date("生日是11月1日", created_at=datetime(2026, 10, 20).timestamp())
        self.assertEqual((d.year, d.month, d.day), (2026, 11, 1))

    def test_is_monthly(self):
        self.assertTrue(is_monthly("每月过一次生日"))
        self.assertFalse(is_monthly("生日是11月1日"))


class TestFormatAtom(unittest.TestCase):
    def test_atom_line(self):
        a = Atom(
            atom_id=1, memory_id=1, content="噩壤说铃光的生日是11月1日",
            layer="owner_to_me", mtype="fact", who_name="噩壤",
            create_time=NOW - 40 * 86400, said_at=NOW - 40 * 86400,
            source="private", status="active", importance=0.7,
        )
        line = format_atom(a, NOW, is_group=False)
        self.assertIn("你说我的生日是11月1日", line)
        self.assertIn("已经过去", line)
        self.assertNotIn("噩壤", line)


if __name__ == "__main__":
    unittest.main()
