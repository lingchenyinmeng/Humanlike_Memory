"""定性时归纳：谁、什么时候、什么事、人物关系。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core.classifier import normalize_digest  # noqa: E402


class TestDigest(unittest.TestCase):
    def test_full(self):
        d = normalize_digest(
            {
                "subject": "他约我周末去唱歌",
                "who_main": "噩壤",
                "when": "12-03 14:40",
                "participants": ["噩壤", "铃光", "噩壤"],
                "relations": [
                    {"a": "噩壤", "b": "铃光", "rel": "主仆"},
                    {"a": "只有一个人"},
                ],
            }
        )
        self.assertEqual(d["subject"], "他约我周末去唱歌")
        self.assertEqual(d["who_main"], "噩壤")
        self.assertEqual(d["when"], "12-03 14:40")
        self.assertEqual(d["participants"], ["噩壤", "铃光"])
        self.assertEqual(d["relations"], [{"a": "噩壤", "b": "铃光", "rel": "主仆"}])

    def test_empty(self):
        self.assertEqual(normalize_digest({}), {})
        self.assertEqual(normalize_digest(None), {})
        self.assertEqual(normalize_digest({"subject": "", "participants": []}), {})

    def test_limits(self):
        d = normalize_digest(
            {
                "subject": "x" * 100,
                "participants": ["a", "b", "c", "d", "e", "f", "g"],
                "relations": [{"a": "a", "b": "b", "rel": "朋友"}] * 9,
            }
        )
        self.assertLessEqual(len(d["subject"]), 60)
        self.assertLessEqual(len(d["participants"]), 5)
        self.assertLessEqual(len(d["relations"]), 4)

    def test_partial(self):
        d = normalize_digest({"subject": "他在群里点名我", "participants": ["他"]})
        self.assertEqual(d["who_main"], "")
        self.assertEqual(d["when"], "")
        self.assertEqual(d["participants"], ["他"])


if __name__ == "__main__":
    unittest.main()
