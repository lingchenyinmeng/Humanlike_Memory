"""回忆输出要和注入一致：换人称 + 标日期。"""
from __future__ import annotations

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core import names  # noqa: E402
from Humanlike_Memory.main import LingguangMemory  # noqa: E402


class _Atom:
    def __init__(self, content, *, who_name="", nature="", emotion="", create_time=0.0,
                 with_owner=0, atom_id=1, person_ids=""):
        self.content = content
        self.who_name = who_name
        self.nature = nature
        self.emotion = emotion
        self.create_time = create_time
        self.with_owner = with_owner
        self.atom_id = atom_id
        self.person_ids = person_ids


def _plugin():
    names.set_names(["铃光"], owner_name="噩壤", owner_aliases=["噩壤", "噩宝"])
    p = LingguangMemory.__new__(LingguangMemory)
    p.conf = {}
    p.data_dir = ""
    return p


class TestRecallLine(unittest.TestCase):
    def test_names_swapped(self):
        p = _plugin()
        atom = _Atom("铃光说他的生日每月过一次", create_time=time.time() - 3 * 86400)
        line = p._recall_line(atom, is_group=False)
        self.assertIn("我", line)
        self.assertNotIn("铃光", line)

    def test_owner_swapped_private(self):
        p = _plugin()
        atom = _Atom("噩壤说让铃光早点睡", create_time=time.time())
        line = p._recall_line(atom, is_group=False)
        self.assertIn("你", line)
        self.assertNotIn("噩壤", line)

    def test_owner_in_group(self):
        p = _plugin()
        atom = _Atom("噩壤说让铃光早点睡", create_time=time.time())
        line = p._recall_line(atom, is_group=True)
        self.assertIn("主人", line)
        self.assertNotIn("噩壤", line)

    def test_date_note_present(self):
        p = _plugin()
        # 12 月 1 日的每月生日
        ts = time.mktime(time.strptime("2026-12-01 13:32", "%Y-%m-%d %H:%M"))
        atom = _Atom("我说他的生日每月过一次，2026年12月1日就是下一次生日", create_time=ts)
        line = p._recall_line(atom, is_group=False)
        self.assertIn("每月一次", line)

    def test_has_id_and_age(self):
        p = _plugin()
        atom = _Atom("测试内容", create_time=time.time() - 3600, atom_id=42)
        line = p._recall_line(atom, is_group=False)
        self.assertIn("#42", line)
        self.assertTrue(("小时前" in line) or ("分钟前" in line) or ("昨天" in line) or ("刚刚" in line), line)

    def test_pronoun_to_you_for_owner_memory(self):
        p = _plugin()
        atom = _Atom(
            "我说他的生日每月过一次", create_time=time.time(), with_owner=1
        )
        line = p._recall_line(atom, is_group=False)
        self.assertIn("你的生日", line)

    def test_pronoun_not_touched_in_group(self):
        p = _plugin()
        atom = _Atom("我说他的生日每月过一次", create_time=time.time(), with_owner=1)
        line = p._recall_line(atom, is_group=True)
        self.assertIn("他", line)
        self.assertNotIn("你的生日", line)


if __name__ == "__main__":
    unittest.main()
