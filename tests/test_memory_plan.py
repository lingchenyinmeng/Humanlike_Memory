"""记忆方案 1~6 条的回归测试：否定保护、注入游标、抽取克制、分级、
新旧冲突留档、复习并入活化。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)


def _fresh_store(name: str, config: dict | None = None):
    from astrbot_plugin_human_like_memory.core.store import MemoryStore

    tmp = os.path.join(tempfile.gettempdir(), f"hlm_{name}.db")
    if os.path.exists(tmp):
        os.remove(tmp)
    store = MemoryStore(tmp, config or {})
    return store, tmp


class TestNegationGuard(unittest.TestCase):
    def test_opposite_meaning_not_similar(self):
        from astrbot_plugin_human_like_memory.core.store import _similar

        self.assertGreaterEqual(_similar("我喜欢猫", "我喜欢猫"), 0.99)
        self.assertEqual(_similar("我喜欢猫", "我不喜欢猫"), 0.0)
        self.assertEqual(_similar("我喜欢猫", "我没喜欢过猫"), 0.0)

    def test_raw_similarity_still_available(self):
        from astrbot_plugin_human_like_memory.core.store import _similar

        raw = _similar("我喜欢猫", "我不喜欢猫", guard=False)
        self.assertGreater(raw, 0.8, "原始相似度应该还是高的")

    def test_false_friends(self):
        from astrbot_plugin_human_like_memory.core.store import negation_signature

        # 这些词里的「不/别」不是否定
        self.assertEqual(negation_signature("别人都说不错"), frozenset())
        self.assertEqual(negation_signature("特别不错"), frozenset())
        self.assertEqual(negation_signature("我不喜欢"), frozenset({"不"}))


class TestLevels(unittest.TestCase):
    def test_derive_floor_and_cap(self):
        from astrbot_plugin_human_like_memory.core.levels import derive

        lv, _ = derive(importance=0.4, mtype="command", subtype="rule")
        self.assertGreaterEqual(lv, 4, "规矩类最低 4")

        lv, _ = derive(importance=0.9, mtype="smalltalk")
        self.assertLessEqual(lv, 1, "闲聊最高 1")

        lv, _ = derive(importance=0.5, content="今天是个纪念日")
        self.assertEqual(lv, 5, "里程碑直接 5")

    def test_boost_stacks(self):
        from astrbot_plugin_human_like_memory.core.levels import derive

        base, _ = derive(importance=0.5)
        boosted, _ = derive(importance=0.5, nature="promise", emotion="anxiety", emotion_intensity=0.9)
        self.assertGreater(boosted, base)

    def test_ties_to_review_days(self):
        from astrbot_plugin_human_like_memory.core.levels import review_interval_days

        self.assertEqual(review_interval_days(1), 1)
        self.assertEqual(review_interval_days(3), 7)
        self.assertEqual(review_interval_days(5), 60)


class TestStoreLevelsAndReview(unittest.TestCase):
    def test_level_written_and_model_override(self):
        from astrbot_plugin_human_like_memory.core.models import Atom

        async def run():
            store, tmp = _fresh_store("level_a")
            await store.initialize()
            a = Atom(content="她答应以后会早睡", nature="promise", mtype="promise",
                     importance=0.7, status="active")
            a.ttl_days = a.compute_ttl()
            ids = await store.add_atoms([a])
            got = await store.get_atom(ids[0])
            self.assertGreaterEqual(got.level, 1)
            self.assertEqual(got.level_by, "rule")

            # 主人/模型改成 5，之后不再被规则覆盖
            await store.set_level(ids[0], 5, by="owner", reason="手改")
            got = await store.get_atom(ids[0])
            self.assertEqual(got.level, 5)
            self.assertEqual(got.level_by, "owner")
            os.remove(tmp)

        asyncio.run(run())

    def test_review_activation_seeded(self):
        from astrbot_plugin_human_like_memory.core.models import Atom

        async def run():
            store, tmp = _fresh_store("level_b")
            await store.initialize()
            a = Atom(content="她说周末想去看海", mtype="fact", nature="fact",
                     importance=0.6, status="active")
            a.ttl_days = a.compute_ttl()
            ids = await store.add_atoms([a])
            act = await store.get_activation(ids[0])
            self.assertIsNotNone(act, "普通记忆应该排上复习")
            self.assertEqual(int(act.get("review") or 0), 1)
            self.assertGreater(float(act.get("next_at") or 0), time.time())
            os.remove(tmp)

        asyncio.run(run())


class TestInjectCursor(unittest.TestCase):
    def test_cursor_and_cooldown(self):
        from astrbot_plugin_human_like_memory.core.models import Atom

        async def run():
            store, tmp = _fresh_store("cursor")
            await store.initialize()
            a = Atom(content="记得带伞", mtype="fact", nature="fact",
                     importance=0.6, status="active", session_id="s1")
            a.ttl_days = a.compute_ttl()
            ids = await store.add_atoms([a])

            self.assertEqual(await store.load_inject_cursor("s1"), [])
            await store.save_inject_cursor("s1", ids, keep=20)
            self.assertEqual(await store.load_inject_cursor("s1"), ids)

            await store.mark_injected(ids)
            recent = await store.recent_injected_ids("s1", cooldown_hours=6)
            self.assertIn(ids[0], recent)
            old = await store.recent_injected_ids("s1", cooldown_hours=0)
            self.assertNotIn(ids[0], old)
            os.remove(tmp)

        asyncio.run(run())


class TestSupersede(unittest.TestCase):
    def test_conflict_keeps_old_and_marks(self):
        from astrbot_plugin_human_like_memory.core.models import Atom

        async def run():
            store, tmp = _fresh_store(
                "supersede", {"staging_similarity_threshold": 0.85, "supersede_mid_threshold": 0.55}
            )
            await store.initialize()
            a = Atom(content="我喜欢猫", mtype="fact", nature="fact",
                     importance=0.6, status="active", session_id="s")
            a.ttl_days = a.compute_ttl()
            ids = await store.add_atoms([a])

            b = Atom(content="我不喜欢猫", mtype="fact", nature="fact",
                     importance=0.6, status="active", session_id="s")
            b.ttl_days = b.compute_ttl()
            ids2 = await store.add_atoms([b])
            self.assertNotEqual(ids[0], ids2[0], "意思相反的应该是两条，不是强化旧条")

            old = await store.get_atom(ids[0])
            self.assertEqual(old.status, "archived")
            self.assertEqual(old.superseded_by, ids2[0])
            os.remove(tmp)

        asyncio.run(run())

    def test_same_meaning_still_reinforced(self):
        from astrbot_plugin_human_like_memory.core.models import Atom

        async def run():
            store, tmp = _fresh_store("reinforce")
            await store.initialize()
            a = Atom(content="我喜欢猫", mtype="fact", nature="fact",
                     importance=0.6, status="active", session_id="s")
            a.ttl_days = a.compute_ttl()
            ids = await store.add_atoms([a])
            b = Atom(content="我喜欢猫", mtype="fact", nature="fact",
                     importance=0.6, status="active", session_id="s")
            b.ttl_days = b.compute_ttl()
            ids2 = await store.add_atoms([b])
            self.assertEqual(ids[0], ids2[0], "同一件事应该强化旧条")
            os.remove(tmp)

        asyncio.run(run())


class TestExtractionFilter(unittest.TestCase):
    def test_filter(self):
        from astrbot_plugin_human_like_memory.core.summarizer import Summarizer

        class _Ctx:
            pass

        s = Summarizer(_Ctx(), {"max_atoms_per_extract": 3, "min_fact_len": 4})
        facts = [
            "他说下周要去出差",
            "你今天累不累？",
            "听说他要搬家了",
            "嗯",
            "她说想养只猫",
            "他说下周要去出差",  # 重复
            "明天可能下雨",
            "她说想养只猫和狗",
        ]
        out = s._filter_facts(facts)
        self.assertLessEqual(len(out), 3)
        self.assertTrue(all("？" not in x for x in out))
        self.assertTrue(all(len(x) >= 4 for x in out))
        self.assertEqual(len(out), len(set(out)), "不该有重复")


if __name__ == "__main__":
    unittest.main()
