"""跨插件参数：别家插件能改我的参数，越界会被夹。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core.params import (  # noqa: E402
    SCOPE_LEARNING,
    SCOPE_MEMORY,
    SPECS,
    ParamStore,
    coerce,
)


class TestParams(unittest.TestCase):
    def test_coerce_and_specs(self):
        self.assertEqual(coerce(SCOPE_MEMORY, "ttl_scale", 1.8), 1.8)
        self.assertEqual(coerce(SCOPE_MEMORY, "ttl_scale", 99), 5.0)
        self.assertEqual(coerce(SCOPE_MEMORY, "recall_top_k", 3), 3)
        self.assertIn("ttl_scale", SPECS[SCOPE_MEMORY])
        self.assertIn("growth_per_hour", SPECS[SCOPE_LEARNING])
        with self.assertRaises(KeyError):
            coerce(SCOPE_MEMORY, "不存在", 1)

    def test_set_get_override(self):
        async def run():
            tmp = os.path.join(tempfile.gettempdir(), "pfx2", "Humanlike_Memory")
            os.makedirs(tmp, exist_ok=True)
            ps = ParamStore(tmp, SCOPE_MEMORY)
            ok, _, v = await ps.set("ttl_scale", 1.6, by="personality", reason="怕被忘")
            self.assertTrue(ok)
            self.assertEqual(v, 1.6)
            eff = await ps.all_effective({"ttl_scale": 1.0, "recall_top_k": 8})
            self.assertEqual(eff["ttl_scale"], 1.6)
            self.assertEqual(eff["recall_top_k"], 8)
            bad, msg, _ = await ps.set("ttl_scale", "abc")
            self.assertFalse(bad)

        asyncio.run(run())

    def test_cross_scope(self):
        async def run():
            tmp = os.path.join(tempfile.gettempdir(), "pfx3", "Humanlike_Learning")
            os.makedirs(tmp, exist_ok=True)
            ps = ParamStore(tmp, SCOPE_LEARNING)
            ok, _, _ = await ps.set("need_threshold", 0.5, by="personality")
            self.assertTrue(ok)
            self.assertEqual(await ps.get("need_threshold"), 0.5)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
