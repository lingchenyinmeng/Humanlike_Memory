"""把「A说…，B说…，A又回…」这种多人混在一条的原子拆开，一人一条。

背景：总结器有时把两个人的对话塞进一条事实，原子只能记一个 who_name，
于是「她自己说的话」被记成「主人说的」。这个工具把这类原子拆成单说话人的多条。

用法：
    python tools/split_multi_speaker_atoms.py --dry-run   # 只看会怎么拆
    python tools/split_multi_speaker_atoms.py --apply     # 真改（记得先备份）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core import names  # noqa: E402
from astrbot_plugin_human_like_memory.core.classifier import (  # noqa: E402
    build_atoms,
    split_fact_speakers,
)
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
CFG = os.path.join(
    os.path.dirname(os.path.dirname(DB)),
    "config",
    "astrbot_plugin_human_like_memory_config.json",
)


def load_cfg() -> dict:
    try:
        with open(CFG, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    cfg = load_cfg()
    bot_names = [x.strip() for x in str(cfg.get("bot_aliases") or "").split(",") if x.strip()]
    bn = str(cfg.get("bot_name") or "").strip()
    if bn:
        bot_names.insert(0, bn)
    bot_names = sorted(set(bot_names))
    owner_name = str(cfg.get("owner_name") or "").strip()
    owner_id = str(cfg.get("owner_qq") or "").strip()
    bot_id = str(cfg.get("bot_qq") or "").strip()
    names.set_names(
        bot_names=bot_names or None,
        owner_name=owner_name,
        owner_aliases=[owner_name] if owner_name else None,
    )

    raw = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    name_map: dict[str, tuple[str, str]] = {}
    for nm, wid, cnt in raw.execute(
        "SELECT who_name, who_id, COUNT(*) FROM atoms "
        "WHERE COALESCE(who_name,'')!='' GROUP BY who_name, who_id ORDER BY COUNT(*) DESC"
    ):
        name_map.setdefault(str(nm), (str(wid or ""), str(nm)))
    for b in bot_names:
        name_map.setdefault(b, (bot_id, b))
    ids = [r[0] for r in raw.execute(
        "SELECT id FROM atoms WHERE status IN ('active','candidate','dormant') ORDER BY id"
    )]
    raw.close()

    store = MemoryStore(DB)
    await store.initialize()

    planned = []
    for aid in ids:
        atom = await store.get_atom(aid)
        if atom is None:
            continue
        segs = split_fact_speakers(atom.content, names=name_map, bot_names=set(bot_names))
        if len(segs) <= 1 or any(not s for s, _ in segs):
            continue
        planned.append((atom, segs))
        if args.limit and len(planned) >= args.limit:
            break

    print(f"待拆分原子: {len(planned)}")
    for atom, segs in planned[:5]:
        print(f"\n#{atom.atom_id} (who={atom.who_name}, {atom.layer}) {atom.content[:70]}")
        for spk, seg in segs:
            print(f"   [{spk}] {seg[:60]}")

    if not args.apply:
        print("\n（dry-run，未改动）")
        return

    done = 0
    for atom, segs in planned:
        new_atoms = []
        for spk, seg in segs:
            wid, wname = name_map.get(spk, (bot_id if spk in bot_names or spk == "我" else "", spk))
            built = build_atoms(
                [seg],
                memory_id=atom.memory_id,
                owner_id=owner_id,
                owner_name=owner_name,
                who_id=wid,
                who_name=wname,
                source=atom.source,
                said_at=atom.said_at,
                context=atom.context,
                importance=atom.importance,
                session_id=atom.session_id,
                persona_id=atom.persona_id,
                topic=atom.topic,
                fact_who={seg: (wid, wname)},
                bot_names=bot_names,
                owner_private=bool(atom.with_owner),
            )
            for b in built:
                b.create_time = atom.create_time
                b.said_at = atom.said_at
                b.status = atom.status
                b.metadata = dict(atom.metadata or {})
                new_atoms.append(b)
        if len(new_atoms) < 2:
            continue
        try:
            await store.add_atoms(new_atoms, enable_dedup=False)
            await store.delete_atom(atom.atom_id)
            done += 1
        except Exception as e:
            print(f"  #{atom.atom_id} 失败: {e!r}")
    print(f"\n完成：拆分 {done} 条原子")


if __name__ == "__main__":
    asyncio.run(main())
