"""名字配置：机器人叫什么、主人叫什么。

各模块的正则不再写死具体名字，统一从这里取。
`main.initialize` 启动时用配置调 `set_names()`。
"""
from __future__ import annotations

import re

# 默认值只做兜底，真实值由配置覆盖（发布版不写死任何具体角色名）
BOT_NAMES: set[str] = set()
OWNER_NAME: str = ""
OWNER_ALIASES: set[str] = set()
_FALLBACK_BOT = "机器人"


def set_names(
    bot_names=None,
    owner_name: str = "",
    owner_aliases=None,
) -> None:
    global BOT_NAMES, OWNER_NAME, OWNER_ALIASES
    clean = {str(x).strip() for x in (bot_names or []) if str(x).strip()}
    if clean:
        BOT_NAMES = clean
    aliases = {str(x).strip() for x in (owner_aliases or []) if str(x).strip()}
    if owner_name:
        OWNER_NAME = str(owner_name).strip()
        aliases.add(OWNER_NAME)
    if aliases:
        OWNER_ALIASES = aliases


def bot_alt() -> str:
    """机器人的名字正则分支（长名字优先，避免被短名字吃掉）。"""
    items = sorted(BOT_NAMES, key=len, reverse=True)
    return "|".join(re.escape(x) for x in items) or _FALLBACK_BOT


def owner_alt() -> str:
    """主人的正则分支：主人 / 配置的主人名和别名。"""
    items = ["主人"]
    for x in sorted(OWNER_ALIASES or ({OWNER_NAME} if OWNER_NAME else set()), key=len, reverse=True):
        if x:
            items.insert(0, x)
    return "|".join(re.escape(x) for x in items)


def fill(pattern: str) -> str:
    """把 {BOT} / {OWNER} 换成当前名字。"""
    return (
        str(pattern)
        .replace("{BOT}", bot_alt())
        .replace("{OWNER}", owner_alt())
    )


def is_bot_name(name: str) -> bool:
    n = str(name or "").strip()
    return bool(n) and n in BOT_NAMES


def is_owner_name(name: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return False
    if n in OWNER_ALIASES or n == "主人":
        return True
    return bool(OWNER_NAME) and n == OWNER_NAME


def owner_names() -> set[str]:
    """所有会被当成「主人」的名字。"""
    out = {x for x in OWNER_ALIASES if x}
    if OWNER_NAME:
        out.add(OWNER_NAME)
    out.add("主人")
    return out


def bot_names() -> set[str]:
    return set(BOT_NAMES)


__all__ = [
    "BOT_NAMES",
    "OWNER_NAME",
    "OWNER_ALIASES",
    "set_names",
    "bot_alt",
    "owner_alt",
    "fill",
    "is_bot_name",
    "is_owner_name",
    "owner_names",
    "bot_names",
]
