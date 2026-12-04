"""给已有的普通记忆补排「复习」活化（并入活化通道，不另开调度）。

只处理：近 N 天、档位 ≥ min-level、还没有任何活化种子的记忆。
用法：
    python tools/seed_reviews.py --days 14 --min-level 3 --limit 200 [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core.store import MemoryStore  # noqa: E402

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


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--min-level", type=int, default=3)
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    store = MemoryStore(DB, {})
    await store.initialize()
    since = time.time() - max(1, args.days) * 86400
    async with store._connect() as db:
        cur = await db.execute(
            "SELECT a.id FROM atoms a "
            "WHERE a.status = 'active' AND a.level >= ? AND a.create_time >= ? "
            "AND COALESCE(a.superseded_by, 0) = 0 "
            "AND NOT EXISTS (SELECT 1 FROM activations t WHERE t.atom_id = a.id) "
            "ORDER BY a.level DESC, a.create_time DESC LIMIT ?",
            (int(args.min_level), since, int(args.limit)),
        )
        ids = [int(r[0]) for r in await cur.fetchall()]
        print(f"候选 {len(ids)} 条（近 {args.days} 天，档位≥{args.min_level}）")
        if not args.apply:
            print("（dry-run，未改动）")
            return
        done = 0
        for aid in ids:
            atom = await store.get_atom(aid)
            if atom is None:
                continue
            await store._seed_review(db, atom)
            done += 1
        await db.commit()
    print(f"已排复习: {done} 条")


if __name__ == "__main__":
    asyncio.run(main())
