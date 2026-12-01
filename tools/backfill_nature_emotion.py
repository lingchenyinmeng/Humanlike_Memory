"""按新规则重判旧原子的定性 + 情绪（一次性回填）。

用法（插件根目录）：
    python tools/backfill_nature_emotion.py --dry-run
    python tools/backfill_nature_emotion.py --apply

只改 nature / nature_conf / nature_meta / emotion / emotion_conf / emotion_meta / nature_reason，
不动内容、不动重要性。批量事务写入，3000 条约 1 秒。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from astrbot_plugin_human_like_memory.core.emotion import classify_emotion  # noqa: E402
from astrbot_plugin_human_like_memory.core.nature import resolve_full  # noqa: E402


def find_db() -> str:
    explicit = os.environ.get("HLM_DB", "").strip()
    if explicit and os.path.isfile(explicit):
        return explicit
    base = os.path.join(
        os.path.dirname(os.path.dirname(ROOT)),
        "plugin_data",
        "astrbot_plugin_human_like_memory",
        "memory.db",
    )
    return base


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    db_path = find_db()
    if not os.path.isfile(db_path):
        raise SystemExit(f"找不到记忆库：{db_path}")
    print("库:", db_path)

    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT id, content, mtype, nature, emotion, valence, arousal, who_name "
            "FROM atoms WHERE status IN ('active','candidate','dormant') ORDER BY id ASC"
        )
    ]
    if args.limit:
        rows = rows[: args.limit]
    print("待判:", len(rows))

    upd = []
    changed_n = changed_e = 0
    samples = []
    for r in rows:
        rf = resolve_full(str(r["mtype"] or "fact"), str(r["content"] or ""))
        emo = classify_emotion(
            str(r["content"] or ""),
            nature=str(rf["nature"]),
            valence=float(r["valence"] or 0),
            arousal=float(r["arousal"] or 0),
            speaker=str(r["who_name"] or ""),
            target=str((rf.get("meta") or {}).get("target") or ""),
        )
        if str(rf["nature"]) != str(r["nature"] or ""):
            changed_n += 1
            if len(samples) < 10:
                samples.append((r["id"], r["nature"], rf["nature"], str(r["content"])[:40]))
        if str(emo["emotion"]) != str(r["emotion"] or ""):
            changed_e += 1
        upd.append(
            (
                str(rf["nature"]),
                round(float(rf["conf"]), 2),
                json.dumps(rf.get("meta") or {}, ensure_ascii=False),
                str(emo["emotion"]),
                round(float(emo["conf"]), 2),
                json.dumps(
                    {
                        "secondary": emo.get("secondary") or [],
                        "intensity": emo.get("intensity") or 0.0,
                        "who": emo.get("who") or "",
                        "by": "backfill",
                    },
                    ensure_ascii=False,
                ),
                str(rf["reason"] or "")[:200],
                int(r["id"]),
            )
        )

    print(f"定性会变: {changed_n} | 情绪会变: {changed_e}")
    for s in samples:
        print(f"  #{s[0]} {s[1] or '-'} -> {s[2]}  {s[3]}")
    if args.apply:
        with db:
            db.executemany(
                "UPDATE atoms SET nature=?, nature_conf=?, nature_meta=?, "
                "emotion=?, emotion_conf=?, emotion_meta=?, nature_reason=? WHERE id=?",
                upd,
            )
        print("已写入", len(upd))
    else:
        print("(dry-run，没写库；加 --apply 才写)")
    db.close()


if __name__ == "__main__":
    main()
