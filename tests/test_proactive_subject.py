"""主动想起时不能把别人的事说成自己的：记忆主角归属回归。"""
from __future__ import annotations

import asyncio
import os
import sys
import time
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
    def __init__(self, rows=None):
        self.hits = []
        self.rows = rows or []

    async def record_hit(self, atom_id, **kw):
        self.hits.append((atom_id, kw))

    async def list_activations(self, *, kind="", limit=200):
        return list(self.rows)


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

    def test_skip_like_meta_messages(self):
        p = _plugin(_Provider(""))
        self.assertTrue(p._is_skip_like("SKIP"))
        self.assertTrue(p._is_skip_like("不用提，那只是脑袋巴乌的一句玩笑话。"))
        self.assertTrue(p._is_skip_like("还是不提了，算了。"))
        self.assertFalse(p._is_skip_like("主人，你前天说嗓子肿了，现在好些了吗？"))

    def test_due_review_is_silent_not_proactive(self):
        async def run():
            review = dict(OWNER_THROAT)
            review.update({
                "kind": "cold",
                "spark": 0.32,
                "hit_count": 0,
                "last_hit_at": 0.0,
                "review": 1,
                "review_level": 4,
                "next_at": time.time() - 60,
                "importance": 0.7,
            })
            provider = _Provider("不该用到")
            p = _plugin(provider)
            p.store = _Store([review])
            p.conf.update({
                "activation_enabled": True,
                "cold_activation_enabled": True,
                "review_enabled": True,
                "review_proactive_enabled": False,
                # 0 会被 `or 23` 当成没设置；用 -1 让 in_quiet 恒为 false
                "quiet_start_hour": -1,
                "quiet_end_hour": -1,
                "cold_idle_minutes": 1,
                "cold_min_gap_hours": 0.01,
                "cold_daily_cap": 3,
            })
            p._last_activity_ts = 0.0
            p._last_proactive_ts = 0.0
            p._last_proactive_day = ""
            p._proactive_count = 0
            await p._cold_sparks()
            self.assertEqual(provider.calls, [])
            self.assertEqual(p.context.sent, [])
            self.assertEqual(len(p.store.hits), 1)
            self.assertEqual(p.store.hits[0][0], 5575)
            self.assertGreater(p.store.hits[0][1].get("next_at", 0), time.time())

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
