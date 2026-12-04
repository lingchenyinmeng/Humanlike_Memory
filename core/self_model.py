"""自我模型：从人格库里读「我」是谁（只读，读不到就用空）。

三个插件都用同一份，避免记忆说一个名字、人格说另一个。
"""
from __future__ import annotations

import json
import os
import time

import aiosqlite

_CACHE: dict = {}
_CACHE_TS: float = 0.0
_TTL = 300.0


def personality_db(plugin_data_dir: str) -> str:
    """从本插件的数据目录反推人格库位置。"""
    try:
        root = os.path.dirname(plugin_data_dir)
        cand = os.path.join(
            root, "Humanlike_Personality", "personality.db"
        )
        return cand if os.path.exists(cand) else ""
    except Exception:
        return ""


async def read_self(plugin_data_dir: str, *, force: bool = False) -> dict:
    """读 self_profile；带 5 分钟缓存。"""
    global _CACHE, _CACHE_TS
    now = time.time()
    if not force and _CACHE and now - _CACHE_TS < _TTL:
        return _CACHE
    path = personality_db(plugin_data_dir)
    if not path:
        return _CACHE or {}
    try:
        uri = f"file:{path.replace(os.sep, '/')}?mode=ro"
        async with aiosqlite.connect(uri, uri=True) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM self_profile WHERE id = 1")
            row = await cur.fetchone()
    except Exception:
        return _CACHE or {}
    if row is None:
        return {}
    try:
        aliases = json.loads(row["aliases"] or "[]")
    except Exception:
        aliases = []
    data = {
        "version": int(row["version"] or 0),
        "name": str(row["name"] or ""),
        "aliases": [str(x) for x in aliases if str(x).strip()],
        "identity": str(row["identity"] or ""),
        "style": str(row["style"] or ""),
        "boundaries": [],
        "updated_at": float(row["updated_at"] or 0),
    }
    _CACHE = data
    _CACHE_TS = now
    return data


def header(me: dict, *, suffix: str = "") -> str:
    """统一的开头：「【我】我是<名字>：…」。"""
    name = str((me or {}).get("name") or "").strip()
    if not name:
        return ""
    identity = str((me or {}).get("identity") or "").strip()
    text = f"【我】我是{name}"
    if identity:
        text += f"：{identity}"
    if suffix:
        text += f"\n{suffix}"
    return text


__all__ = ["personality_db", "read_self", "header"]
