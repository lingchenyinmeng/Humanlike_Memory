"""主动想起时不能把别人的事说成自己的：记忆主角归属回归。"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core import names  # noqa: E402


class _Resp:
    def __init__(self, text):
        self.completion_text = text


class _Provider:
    def __init__(self, text):
        self.text = text
        self.calls = []

    async def text_chat(self, prompt, system_prompt="", contexts=None):
        self.calls.append(prompt)
        return _Resp(self.text)


class _Ctx:
    def __init__(self, provider):
        self._p = provider
        self.sent = []

    def get_using_provider(self):
        return self._p

    def get_config(self):
        return {}

    async def send_message(self, session, chain):
        self.sent.append((session, chain))


class _Store:
    def __init__(self):
        self.hits = []

    async def record_hit(self, atom_id, **kw):
        self.hits.append((atom_id, kw))


def _plugin(provider):
    from Humanlike_Memory.main import LingguangMemory

    p = LingguangMemory.__new__(LingguangMemory)
    p.conf = {
        "owner_qq": "3022774897",
        "owner_name": "噩壤",
        "bot_name": "铃光",
        "proactive_session": "test:session",
    }
    p.context = _Ctx(provider)
    p.store = _Store()
    p._last_proactive_ts = 0.0
    p._proactive_count = 0
    p._last_proactive_day = ""
    names.set_names(bot_names=["铃光"], owner_name="噩壤", owner_aliases=["噩壤"])
    return p


OWNER_THROAT = {
    "atom_id": 5575,
    "who_id": "3022774897",
    "who_name": "噩壤",
    "content": "噩壤在2026年12月22日23:56说咽喉炎严重了，随后说嗓子肿了且吞咽有异物感",
    "note": "身体/健康",
    "said_at": 1797955887.329064,
    "review": 0,
}


class TestActivationSubject(unittest.TestCase):
    def test_subject_kinds(self):
        p = _plugin(_Provider(""))
        owner = p._activation_subject(OWNER_THROAT)
        self.assertEqual(owner[0], "owner")
        self.assertIn("主人", owner[1])
        self.assertEqual(p._activation_subject({"who_id": "", "who_name": "铃光", "content": "我刚刚..."})[0], "self")
        self.assertEqual(p._activation_subject({"who_id": "999", "who_name": "鲸宝", "content": "鲸宝说..."})[0], "other")
        # 老记忆没有 who_name/who_id 时按开头名字识别
        old = p._activation_subject({"who_id": "", "who_name": "", "content": "噩壤说嗓子肿了"})
        self.assertEqual(old[0], "owner")

    def test_owner_hint(self):
        p = _plugin(_Provider(""))
        hint = p._subject_hint(OWNER_THROAT)
        self.assertIn("主角是主人", hint)
        self.assertIn("不是你", hint)
        self.assertIn("不要把主人的经历、病痛说成你自己的", hint)
        self.assertNotIn("这是你自己的事", hint)

    def test_proactive_prompt_marks_owner_subject(self):
        async def run():
            provider = _Provider("主人，想起你前两天说嗓子肿了，现在好些了吗？")
            p = _plugin(provider)
            await p._proactive_think(OWNER_THROAT)
            self.assertTrue(provider.calls)
            prompt = provider.calls[0]
            self.assertIn("主角是主人（噩壤），不是你", prompt)
            self.assertIn("不要把主人的经历、病痛说成你自己的", prompt)
            self.assertIn("不要替主人编", prompt)
            self.assertIn("噩壤在2026年12月22日23:56说咽喉炎", prompt)
            self.assertNotIn("你在2026年12月22日23:56说咽喉炎", prompt)
            self.assertNotIn("这是你自己的事", prompt)
            self.assertEqual(len(p.context.sent), 1)
            self.assertEqual(p.store.hits[0][0], 5575)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
