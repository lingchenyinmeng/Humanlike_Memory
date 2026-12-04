"""把判错情绪的记忆拉回中性。

背景：模型爱给「只是在陈述事实」的记忆标情绪（比如「他上班忘了拿工服」→ 烦躁）。
现在规则是：原文里既没有该情绪的触发词、也没有任何情绪痕迹 → 改成 neutral。

用法：
    python tools/fix_emotions.py            # 只看会改哪些（干跑）
    python tools/fix_emotions.py --apply    # 真改
    python tools/fix_emotions.py --apply --by rule,llm,backfill
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)

from Humanlike_Memory.core.emotion import (  # noqa: E402
    EMOTION_BY_CODE,
    has_emotion_evidence,
)
from Humanlike_Memory.core.store import MemoryStore  # noqa: E402


def default_db() -> str:
    env = os.environ.get("HLM_DB")
    if env and os.path.exists(env):
        return env
    data = os.path.join(
        os.path.dirname(os.path.dirname(ROOT)),
        "plugin_data",
        "Humanlike_Memory",
        "memory.db",
    )
    return data


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库")
    ap.add_argument("--db", default=default_db(), help="memory.db 路径")
    ap.add_argument(
        "--by",
        default="llm,backfill",
        help="只处理这些来源（逗号分隔：llm/backfill/rule）",
    )
    ap.add_argument("--limit", type=int, default=0, help="最多改多少条（0=全部）")
    ap.add_argument(
        "--all",
        action="store_true",
        help="连正面情绪也一起清（默认只清负面/低信噪的，正面留着）",
    )
    args = ap.parse_args()

    # 默认只清「负面 + 状态类」：这些判错最伤（把陈述事实当成烦躁/担心）
    NEGATIVE = {
        "annoyance", "anger", "resentment", "contempt", "disappointment", "hurt",
        "guilt", "shame", "regret", "loneliness", "missing", "sadness", "fear",
        "anxiety", "worry", "insecurity", "confusion", "disgust", "embarrassment",
        "fatigue", "helpless", "calm", "boredom",
    }
    sources = {s.strip() for s in str(args.by).split(",") if s.strip()}
    store = MemoryStore(args.db, {})
    await store.initialize()

    rows = await store.all_atoms(limit=5000)
    changed = Counter()
    samples = []
    total = 0
    for a in rows:
        raw_meta = getattr(a, "emotion_meta", None)
        if isinstance(raw_meta, dict):
            meta = raw_meta
        else:
            try:
                meta = json.loads(raw_meta or "{}")
            except Exception:
                meta = {}
        old = str(getattr(a, "emotion", "") or "")
        if not old or old == "neutral":
            continue
        if meta.get("by") not in sources:
            continue
        if not args.all and old not in NEGATIVE:
            # 正面情绪不动：好笑/温暖这类即使证据不足，也不至于误导
            continue
        content = str(getattr(a, "content", "") or "")
        if has_emotion_evidence(content, old):
            continue
        total += 1
        if len(samples) < 12:
            samples.append((old, content[:70]))
        changed[old] += 1
        if args.apply and (not args.limit or total <= args.limit):
            await store.set_emotion(
                int(a.atom_id),
                "neutral",
                0.5,
                {
                    "who": "",
                    "intensity": 0.0,
                    "by": "sanitize",
                    "old": old,
                    "at": time.time(),
                },
            )

    print(f"库：{args.db}")
    print(f"来源：{','.join(sorted(sources))}")
    print(f"会被拉回中性的记忆：{total} 条")
    for code, n in changed.most_common():
        name = EMOTION_BY_CODE.get(code, {}).get("name", code)
        print(f"  {name:6s} {code:14s} {n}")
    if samples:
        print("\n示例：")
        for old, text in samples:
            name = EMOTION_BY_CODE.get(old, {}).get("name", old)
            print(f"  [{name}] {text}")
    print("\n已写库" if args.apply else "\n（干跑，没写库；加 --apply 才改）")


asyncio.run(main())
