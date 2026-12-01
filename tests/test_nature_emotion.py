"""定性（nature）与情绪（emotion）回归测试。

跑法（插件根目录）：
    python -m unittest discover -s tests -v

覆盖反馈里那批误判：「笨办法/嘴笨/小笨蛋/引用/否定」不再算真骂，
「你真笨」是批评、「你真笨啊」是真骂、「你真笨呀」是调侃。
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))   # data/plugins
sys.path.insert(0, ROOT)


class TestNature(unittest.TestCase):
    def _n(self, text):
        from astrbot_plugin_human_like_memory.core.nature import classify_raw

        return classify_raw(text)

    def test_bare_insult_is_blame(self):
        r = self._n("你真笨")
        self.assertEqual(r["nature"], "blame")
        self.assertEqual(r["tone"], "neutral")

    def test_hard_particle_is_scold(self):
        for text in ("你真笨啊", "你真笨！", "你真笨!"):
            r = self._n(text)
            self.assertEqual(r["nature"], "scold", text)
            self.assertEqual(r["tone"], "angry", text)

    def test_soft_particle_is_tease(self):
        for text in ("你真笨呀", "小宝贝你真笨呀", "宝贝你真笨呢"):
            r = self._n(text)
            self.assertEqual(r["nature"], "tease", text)
            self.assertEqual(r["tone"], "affectionate", text)

    def test_hard_insult_is_scold(self):
        r = self._n("你他妈真废物")
        self.assertEqual(r["nature"], "scold")
        self.assertGreaterEqual(r["conf"], 0.8)

    def test_benign_phrases_are_fact(self):
        for text in ("我换个笨办法，你那边照着走", "我嘴笨，说不出来"):
            r = self._n(text)
            self.assertEqual(r["nature"], "fact", text)
            self.assertTrue(r["reason"])

    def test_negated_and_quoted_are_fact(self):
        for text in ("我没骂你", "他说「你真笨」"):
            r = self._n(text)
            self.assertEqual(r["nature"], "fact", text)

    def test_self_deprecation_is_emotion(self):
        r = self._n("我真笨")
        self.assertEqual(r["nature"], "emotion")
        self.assertEqual(r["target"], "self")

    def test_affectionate_nick_is_tease(self):
        r = self._n("小笨蛋，过来抱一下")
        self.assertEqual(r["nature"], "tease")

    def test_criticism_is_blame(self):
        r = self._n("你这次确实做错了")
        self.assertEqual(r["nature"], "blame")

    def test_praise(self):
        r = self._n("你今天很好看")
        self.assertEqual(r["nature"], "praise")


class TestEmotion(unittest.TestCase):
    def _e(self, text, nature="", target=""):
        from astrbot_plugin_human_like_memory.core.emotion import classify_emotion

        return classify_emotion(text, nature=nature, target=target, speaker="噩壤")

    def test_lib_size(self):
        from astrbot_plugin_human_like_memory.core.emotion import EMOTIONS

        self.assertGreaterEqual(len(EMOTIONS), 40)

    def test_fatigue(self):
        r = self._e("今天好累")
        self.assertEqual(r["emotion"], "fatigue")
        self.assertEqual(r["who"], "噩壤")

    def test_gratitude(self):
        r = self._e("谢谢你")
        self.assertEqual(r["emotion"], "gratitude")

    def test_hurt_belongs_to_her(self):
        r = self._e("你说我笨", nature="blame", target="me")
        self.assertEqual(r["emotion"], "hurt")
        self.assertEqual(r["who"], "me")

    def test_neutral_fallback(self):
        r = self._e("今天星期三")
        self.assertIn(r["emotion"], ("neutral",))


if __name__ == "__main__":
    unittest.main()
