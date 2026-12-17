"""冷活化因子测试。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core import cold  # noqa: E402


class TestColdWorth(unittest.TestCase):
    def test_level_dominates(self):
        low = cold.worth({"level": 1, "importance": 0.5})
        high = cold.worth({"level": 5, "importance": 0.5})
        self.assertGreater(high["worth"], low["worth"])

    def test_unresolved_and_owner(self):
        plain = cold.worth({"level": 3, "importance": 0.5, "content": "今天天气不错"})
        open_item = cold.worth(
            {
                "level": 3,
                "importance": 0.5,
                "followup": 1,
                "nature": "promise",
                "content": "答应周末带她去唱歌",
            }
        )
        self.assertGreater(open_item["worth"], plain["worth"])
        owned = cold.worth(
            {
                "level": 3,
                "importance": 0.5,
                "with_owner": 1,
                "owner_id": "x",
                "content": "今天天气不错",
            },
            owner_id="owner-1",
        )
        self.assertGreater(owned["worth"], plain["worth"])

    def test_emotion_raises(self):
        neutral = cold.worth({"level": 3, "emotion": "neutral", "content": "吃饭了"})
        warm = cold.worth(
            {
                "level": 3,
                "emotion": "affection",
                "valence": 0.8,
                "arousal": 0.4,
                "content": "他抱了抱我",
            }
        )
        self.assertGreater(warm["worth"], neutral["worth"])

    def test_evidence_and_detail(self):
        weak = cold.worth({"level": 3, "evidence": "想象", "content": "好像"})
        strong = cold.worth(
            {
                "level": 3,
                "evidence": "亲历",
                "content": "2026-12-20 他带我去吃火锅，花了 240 块",
            }
        )
        self.assertGreater(strong["worth"], weak["worth"])

    def test_conflict_penalty(self):
        normal = cold.worth({"level": 4, "content": "他说周末带我去玩"})
        fight = cold.worth(
            {
                "level": 4,
                "nature": "scold",
                "emotion": "anger",
                "valence": -0.9,
                "arousal": 0.9,
                "content": "他骂了我",
            }
        )
        self.assertLess(fight["worth"], normal["worth"])

    def test_weights_parse(self):
        w = cold.parse_weights("level=1,unresolved=0.5,bogus=9")
        self.assertEqual(w["level"], 1.0)
        self.assertEqual(w["unresolved"], 0.5)
        self.assertNotIn("bogus", w)
        self.assertGreater(sum(cold.parse_weights("").values()), 0)

    def test_factor_curve(self):
        self.assertAlmostEqual(cold.cold_factor(0.5), 1.0, places=3)
        self.assertGreater(cold.cold_factor(0.8), 1.0)
        self.assertLess(cold.cold_factor(0.2), 1.0)

    def test_describe(self):
        info = cold.worth(
            {"level": 4, "followup": 1, "content": "答应陪她过生日", "owner_id": "x"},
            owner_id="x",
        )
        text = cold.describe(info, "答应陪她过生日")
        self.assertIn("worth=", text)
        self.assertIn("答应陪她过生日", text)


if __name__ == "__main__":
    unittest.main()
