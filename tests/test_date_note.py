"""日期标注：每月一次要给出具体日期；元话题不推算。"""
from __future__ import annotations

import os
import sys
import time
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core.activation import date_note  # noqa: E402


def _ts(text: str) -> float:
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


class TestMonthly(unittest.TestCase):
    def test_monthly_gives_next_date(self):
        # 今天 12-04，每月 1 号 → 下次 2027-01-01（跨年）
        got = date_note(
            "铃光说他的生日每月过一次，2026年12月1日就是下一次生日",
            _ts("2026-12-01 13:32"),
            _ts("2026-12-04 14:00"),
        )
        self.assertIn("2027-01-01", got)
        self.assertIn("28 天", got)

    def test_monthly_same_month(self):
        # 今天 12-04，每月 15 号 → 12-15
        got = date_note(
            "每月15号交作业", _ts("2026-12-01 10:00"), _ts("2026-12-04 14:00")
        )
        self.assertIn("2026-12-15", got)

    def test_monthly_today(self):
        got = date_note(
            "每月4号例行检查", _ts("2026-12-01 10:00"), _ts("2026-12-04 14:00")
        )
        self.assertIn("就是今天", got)


class TestMetaGuard(unittest.TestCase):
    def test_meta_discussion_no_note(self):
        text = "噩壤说记忆插件对「每个月过一次生日」按周期算，2026年12月1日那次已过，下次是2027年1月1日"
        self.assertEqual(date_note(text, _ts("2026-12-03 14:26"), _ts("2026-12-04 14:00")), "")


class TestSpecificDate(unittest.TestCase):
    def test_past_with_date(self):
        got = date_note(
            "噩壤在2026年12月1日00:08准时祝铃光生日快乐",
            _ts("2026-12-01 13:32"),
            _ts("2026-12-04 14:00"),
        )
        self.assertIn("已经过去 3 天", got)
        self.assertIn("2026-12-01", got)

    def test_future_with_date(self):
        got = date_note(
            "约好2026年12月20日一起吃火锅",
            _ts("2026-12-04 10:00"),
            _ts("2026-12-04 14:00"),
        )
        self.assertIn("还有 16 天", got)
        self.assertIn("2026-12-20", got)


if __name__ == "__main__":
    unittest.main()
