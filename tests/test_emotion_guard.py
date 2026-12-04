"""情绪守卫：没有情绪痕迹的记忆不该被标成烦躁之类。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core.emotion import (  # noqa: E402
    classify_emotion,
    has_emotion_evidence,
)


class TestEvidence(unittest.TestCase):
    def test_factual_no_evidence(self):
        for text in (
            "顾非言在2026年12月3日说上班忘记拿工服了",
            "噩壤要求铃光把「别人说一句我回三句」的毛病改掉",
            "噩壤自称是铃光的主公，坚持要铃光喊主公",
            "鲸宝说不再重复发同一张图，因为图已经贴在上面了",
        ):
            self.assertFalse(has_emotion_evidence(text, "annoyance"), text)

    def test_real_emotion_has_evidence(self):
        self.assertTrue(has_emotion_evidence("烦死了，别发了", "annoyance"))
        self.assertTrue(has_emotion_evidence("哈哈笑死我了", "amusement"))
        self.assertTrue(has_emotion_evidence("委屈……", "hurt"))
        self.assertTrue(has_emotion_evidence("好累啊，今天加班", "fatigue"))

    def test_any_emotion_mark_counts(self):
        # 就算不是这个情绪的触发词，只要有感叹/拟声也算有情绪痕迹
        self.assertTrue(has_emotion_evidence("救命啊这也太离谱了！", "worry"))


class TestClassify(unittest.TestCase):
    def test_bare_fan_no_longer_triggers(self):
        r = classify_emotion("噩壤要求铃光把「别人说一句我回三句」的毛病改掉")
        self.assertEqual(r["emotion"], "neutral")

    def test_real_annoyance_still_works(self):
        r = classify_emotion("好烦啊，又来了")
        self.assertEqual(r["emotion"], "annoyance")
        self.assertGreater(r["conf"], 0.5)

    def test_factual_sentence_neutral(self):
        r = classify_emotion("小火的小肥鱼在2026-11-29说修管道动静大，受不了就只开一小会儿")
        # 「受不了」是触发词，但也确实在表达受不了，判烦躁可以接受
        self.assertIn(r["emotion"], ("annoyance", "neutral"))
        r2 = classify_emotion("鲸宝说等对方描述完再画，别急")
        self.assertEqual(r2["emotion"], "neutral")


if __name__ == "__main__":
    unittest.main()
