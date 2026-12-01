"""时间感知：human_age / time_bucket 的表现。"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core.injector import human_age, time_bucket  # noqa: E402

NOW = datetime(2026, 6, 15, 20, 0, 0).timestamp()


def ago(seconds: float) -> float:
    return NOW - seconds


class TestHumanAge(unittest.TestCase):
    def test_just_now(self):
        self.assertEqual(human_age(ago(30), NOW), "刚刚")
        self.assertEqual(human_age(ago(170), NOW), "刚刚")

    def test_minutes(self):
        self.assertEqual(human_age(ago(300), NOW), "5 分钟前")

    def test_hours(self):
        self.assertEqual(human_age(ago(2 * 3600), NOW), "2 小时前")

    def test_today_part(self):
        # 今天早上 8:30（现在 20:00，隔了 11.5 小时）
        ts = datetime(2026, 6, 15, 8, 30).timestamp()
        self.assertEqual(human_age(ts, NOW), "今天早上")

    def test_yesterday_and_before(self):
        self.assertEqual(human_age(datetime(2026, 6, 14, 22, 0).timestamp(), NOW), "昨天")
        self.assertEqual(human_age(datetime(2026, 6, 13, 10, 0).timestamp(), NOW), "前天")

    def test_days_weeks_months_years(self):
        self.assertEqual(human_age(datetime(2026, 6, 11, 10, 0).timestamp(), NOW), "4 天前")
        self.assertEqual(human_age(datetime(2026, 6, 3, 10, 0).timestamp(), NOW), "上周")
        self.assertEqual(human_age(datetime(2026, 5, 10, 10, 0).timestamp(), NOW), "5 周前")
        self.assertEqual(human_age(datetime(2026, 2, 10, 10, 0).timestamp(), NOW), "4 个月前")
        self.assertEqual(human_age(datetime(2025, 6, 10, 10, 0).timestamp(), NOW), "去年")


class TestTimeBucket(unittest.TestCase):
    def test_buckets(self):
        self.assertEqual(time_bucket(ago(60), NOW), "刚刚")
        self.assertEqual(time_bucket(ago(3 * 3600), NOW), "今天")
        self.assertEqual(time_bucket(datetime(2026, 6, 14, 20, 0).timestamp(), NOW), "昨天")
        self.assertEqual(time_bucket(datetime(2026, 6, 10, 20, 0).timestamp(), NOW), "前几天")
        self.assertEqual(time_bucket(datetime(2026, 3, 1, 20, 0).timestamp(), NOW), "更早")


if __name__ == "__main__":
    unittest.main()
