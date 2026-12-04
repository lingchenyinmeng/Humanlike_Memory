"""知识边界自检：模型对着证据判把握度。"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core import selfcheck as sc  # noqa: E402


class TestParseJudge(unittest.TestCase):
    def test_labels_follow_p(self):
        self.assertEqual(sc.label_for(0.9), sc.LABEL_KNOW)
        self.assertEqual(sc.label_for(0.5), sc.LABEL_MAYBE)
        self.assertEqual(sc.label_for(0.1), sc.LABEL_UNKNOWN)

    def test_parse_keeps_p(self):
        got = sc.parse_judge(
            '{"p": 0.82, "label": "知道", "reason": "记忆里有", "missing": ""}'
        )
        self.assertEqual(got["p"], 0.82)
        self.assertEqual(got["label"], sc.LABEL_KNOW)

    def test_label_corrected_by_p(self):
        # 模型写飘了标签，以 p 为准
        got = sc.parse_judge('{"p": 0.2, "label": "知道", "reason": "随口说的"}')
        self.assertEqual(got["label"], sc.LABEL_UNKNOWN)
        self.assertEqual(got["claimed"], "知道")

    def test_bad_json(self):
        self.assertEqual(sc.parse_judge("随便说说"), {})
        self.assertEqual(sc.parse_judge('{"label":"知道"}'), {})

    def test_clamp(self):
        self.assertEqual(sc.parse_judge('{"p": 3}')["p"], 1.0)
        self.assertEqual(sc.parse_judge('{"p": -1}')["p"], 0.0)


class TestQuestionDetect(unittest.TestCase):
    def test_questions(self):
        for q in ("什么是零知识证明", "你知道她生日吗", "为什么天是蓝的？", "怎么学唱歌"):
            self.assertTrue(sc.looks_like_question(q), q)

    def test_not_questions(self):
        for q in ("今天好累", "我先睡了", "嗯嗯"):
            self.assertFalse(sc.looks_like_question(q), q)

    def test_too_long(self):
        self.assertFalse(sc.looks_like_question("啊" * 200 + "？"))


class TestPrompt(unittest.TestCase):
    def test_evidence_rendered(self):
        sys_p, user_p = sc.build_judge_prompt(
            "她的生日是哪天",
            [{"kind": "记忆", "text": "生日每月过一次，下次 2027-01-01"}],
            bot_name="铃光",
        )
        self.assertIn("铃光", sys_p)
        self.assertIn("她的生日是哪天", user_p)
        self.assertIn("[记忆]", user_p)
        self.assertIn("2027-01-01", user_p)

    def test_no_evidence(self):
        _, user_p = sc.build_judge_prompt("量子纠缠", [])
        self.assertIn("什么都没检索到", user_p)


if __name__ == "__main__":
    unittest.main()
