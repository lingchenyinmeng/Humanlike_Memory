"""多人混在一条事实里要拆开——不拆就会把「我说的话」记成「他说的」。"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core.classifier import split_fact_speakers  # noqa: E402

NAMES = {"噩壤": ("3022774897", "噩壤"), "鲸宝": ("123", "鲸宝")}
BOTS = {"铃光", "小光"}

BUG_FACT = (
    "噩壤对铃光说谢谢改动，铃光说不用谢，这几处都是自己踩坑改出来的，"
    "但最想知道「想好了再说」会不会把该说的也咽回去，噩壤回「那就是你自己思考咯」"
)


class TestSplitFactSpeakers(unittest.TestCase):
    def test_bug_case(self):
        segs = split_fact_speakers(BUG_FACT, names=NAMES, bot_names=BOTS)
        self.assertEqual([s for s, _ in segs], ["噩壤", "铃光", "噩壤"])
        # 「会不会把该说的也咽回去」必须落在铃光那段
        self.assertIn("咽回去", segs[1][1])
        self.assertNotIn("咽回去", segs[0][1])
        self.assertNotIn("咽回去", segs[2][1])

    def test_single_speaker_untouched(self):
        segs = split_fact_speakers("噩壤说今天很累", names=NAMES, bot_names=BOTS)
        self.assertEqual(segs, [("", "噩壤说今天很累")])

    def test_two_speakers(self):
        segs = split_fact_speakers(
            "噩壤说别熬夜，铃光答应了", names=NAMES, bot_names=BOTS
        )
        self.assertEqual([s for s, _ in segs], ["噩壤", "铃光"])

    def test_three_speakers(self):
        segs = split_fact_speakers(
            "鲸宝说他不来了，噩壤说他也不去了，铃光说那我等你们",
            names=NAMES,
            bot_names=BOTS,
        )
        self.assertEqual([s for s, _ in segs], ["鲸宝", "噩壤", "铃光"])

    def test_consecutive_same_speaker_merged(self):
        segs = split_fact_speakers(
            "噩壤说别熬夜，噩壤又说早点睡，铃光答应了",
            names=NAMES,
            bot_names=BOTS,
        )
        self.assertEqual([s for s, _ in segs], ["噩壤", "铃光"])
        self.assertIn("早点睡", segs[0][1])

    def test_no_names(self):
        self.assertEqual(split_fact_speakers("", names=NAMES, bot_names=BOTS), [])


if __name__ == "__main__":
    unittest.main()
