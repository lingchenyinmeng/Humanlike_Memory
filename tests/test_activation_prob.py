"""活化因子概率回归测试：热提高、冷压低、重要性走指数。"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)


class TestActivationProbability(unittest.TestCase):
    def test_importance_factor_monotonic(self):
        from astrbot_plugin_human_like_memory.core.activation import importance_factor

        vals = [importance_factor(i / 10, k=2.2) for i in range(11)]
        for a, b in zip(vals, vals[1:]):
            self.assertLess(a, b)
        self.assertAlmostEqual(importance_factor(0.5, k=2.2), 1.0, places=3)
        self.assertGreater(importance_factor(0.9, k=2.2), 2.0)
        self.assertLess(importance_factor(0.1, k=2.2), 0.5)

    def test_cold_steeper(self):
        from astrbot_plugin_human_like_memory.core.activation import importance_factor

        self.assertGreater(
            importance_factor(0.9, k=2.8), importance_factor(0.9, k=2.2)
        )

    def test_cooldown_blocks(self):
        from astrbot_plugin_human_like_memory.core.activation import hit_probability

        import time

        p = hit_probability(
            0.8, hit_count=0, last_hit_at=time.time(), cd_days=7.0
        )
        self.assertEqual(p, 0.0)

    def test_relevance_factor_order(self):
        from astrbot_plugin_human_like_memory.core.activation import relevance_factor

        d = relevance_factor("direct")
        m = relevance_factor("mention")
        a = relevance_factor("about")
        u = relevance_factor("unrelated")
        self.assertGreater(d, m)
        self.assertGreater(m, a)
        self.assertGreater(a, u)
        self.assertEqual(a, 1.0)
        self.assertEqual(relevance_factor(""), 1.0)

    def test_relevance_factor_parses_spec(self):
        from astrbot_plugin_human_like_memory.core.activation import relevance_factor

        self.assertEqual(relevance_factor("direct", "direct=3.5"), 3.5)
        self.assertEqual(relevance_factor("about", "direct=3.5"), 1.0)
