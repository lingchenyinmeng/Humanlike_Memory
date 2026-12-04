"""热活化「先思考一轮」：想完再决定注入什么。"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core import names  # noqa: E402


class _Resp:
    def __init__(self, text):
        self.completion_text = text


class _Provider:
    def __init__(self, text, *, fail=False):
        self.text = text
        self.fail = fail
        self.calls = []

    async def text_chat(self, prompt, system_prompt="", contexts=None):
        self.calls.append(prompt)
        if self.fail:
            raise RuntimeError("boom")
        return _Resp(self.text)


class _Context:
    def __init__(self, provider):
        self._p = provider

    def get_using_provider(self):
        return self._p


class _Store:
    def __init__(self, rows):
        self.rows = rows
        self.hits = []

    async def list_activations(self, *, kind="", limit=200):
        return self.rows

    async def record_hit(self, atom_id, **kw):
        self.hits.append(atom_id)


class _Event:
    message_str = "今天好无聊"

    def is_private_chat(self):
        return True

    def get_sender_name(self):
        return "噩壤"


ROW = {
    "atom_id": 1,
    "content": "噩壤说11月1日快到了还有三天，问我是不是不想过生日",
    "note": "重要日期",
    "spark": 0.95,
    "hit_count": 0,
    "last_hit_at": 0,
    "importance": 1.0,
    "said_at": 0,
    "metadata": '{"relevance": "direct"}',
}


def _make(provider):
    from astrbot_plugin_human_like_memory.main import LingguangMemory

    plugin = LingguangMemory.__new__(LingguangMemory)
    plugin.conf = {
        "hot_think_enabled": True,
        "activation_prob_factor": 1.0,
        "hot_prob_base": 3.0,
        "imp_exp_k_hot": 2.2,
        "hot_relevance_weights": "direct=2.0,mention=1.5,about=1.0,unrelated=0.4",
    }
    plugin.context = _Context(provider)
    plugin.store = _Store([ROW])
    names.set_names(bot_names=["铃光"], owner_name="噩壤", owner_aliases=["噩壤"])
    return plugin


class TestHotThink(unittest.TestCase):
    def setUp(self):
        import random

        self._orig = random.random
        random.random = lambda: 0.0  # 保证一定命中

    def tearDown(self):
        import random

        random.random = self._orig

    def test_think_then_say(self):
        p = _Provider("那次生日你笑得可开心了")
        plugin = _make(p)
        text = asyncio.run(plugin._hot_spark(_Event()))
        self.assertIn("[你心里刚浮起一念]", text)
        self.assertIn("那次生日你笑得可开心了", text)
        self.assertNotIn("噩壤", text)
        self.assertTrue(p.calls, "应该调用过一次思考")
        self.assertIn("SKIP", p.calls[0])

    def test_think_skip(self):
        p = _Provider("SKIP")
        plugin = _make(p)
        text = asyncio.run(plugin._hot_spark(_Event()))
        self.assertEqual(text, "")

    def test_think_failure_falls_back(self):
        p = _Provider("", fail=True)
        plugin = _make(p)
        text = asyncio.run(plugin._hot_spark(_Event()))
        self.assertIn("[你此刻突然想起]", text)
        self.assertIn("我", text)

    def test_think_disabled(self):
        p = _Provider("不会用到")
        plugin = _make(p)
        plugin.conf["hot_think_enabled"] = False
        text = asyncio.run(plugin._hot_spark(_Event()))
        self.assertIn("[你此刻突然想起]", text)
        self.assertEqual(p.calls, [])


if __name__ == "__main__":
    unittest.main()
