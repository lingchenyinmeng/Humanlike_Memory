"""给老记忆补 level（0~5）。

用法：
    python tools/backfill_levels.py            # 只看会怎么分
    python tools/backfill_levels.py --apply    # 真写库
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core import levels  # noqa: E402

def _default_db() -> str:
    """默认库位置：插件目录 → 上一级 plugins → data/plugin_data/...（可用 HLM_DB 覆盖）"""
    env = str(os.environ.get("HLM_DB") or "").strip()
    if env:
        return env
    data_dir = os.path.dirname(os.path.dirname(ROOT))
    return os.path.join(
        data_dir, "plugin_data", "astrbot_plugin_human_like_memory", "memory.db"
    )


DB = _default_db()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT id, content, importance, mtype, subtype, nature, emotion, emotion_meta, level, level_by "
        "FROM atoms WHERE COALESCE(level, 0) = 0 OR COALESCE(level_by, '') = ''"
    ).fetchall()
    print("需要补档位:", len(rows))

    dist: dict[int, int] = {}
    updates = []
    for r in rows:
        try:
            meta = json.loads(r["emotion_meta"] or "{}")
        except Exception:
            meta = {}
        lv, reason = levels.derive(
            importance=float(r["importance"] or 0.5),
            nature=str(r["nature"] or ""),
            mtype=str(r["mtype"] or ""),
            subtype=str(r["subtype"] or ""),
            emotion=str(r["emotion"] or ""),
            emotion_intensity=float(meta.get("intensity") or 0) if isinstance(meta, dict) else 0.0,
            content=str(r["content"] or ""),
        )
        dist[lv] = dist.get(lv, 0) + 1
        updates.append((lv, reason, "rule", int(r["id"])))

    print("分布:", {k: dist[k] for k in sorted(dist)})
    for r in rows[:5]:
        print(f"  #{r['id']} imp={r['importance']} mtype={r['mtype']} nature={r['nature']} | {str(r['content'])[:40]}")

    if not args.apply:
        print("（dry-run，未改动）")
        return

    with con:
        con.executemany(
            "UPDATE atoms SET level = ?, level_reason = ?, level_by = ? WHERE id = ?",
            updates,
        )
    print("已写库:", len(updates))
    con.close()


if __name__ == "__main__":
    main()
