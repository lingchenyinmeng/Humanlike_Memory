"""名字配置：机器人叫什么、主人叫什么。

各模块的正则不再写死具体名字，统一从这里取。
`main.initialize` 启动时用配置调 `set_names()`。
"""
from __future__ import annotations

import re

# 默认值只做兜底，真实值由配置覆盖
BOT_NAMES: set[str] = {"铃光", "小光"}
OWNER_NAME: str = ""


def set_names(bot_names=None, owner_name: str = "") -> None:
    global BOT_NAMES, OWNER_NAME
    clean = {str(x).strip() for x in (bot_names or []) if str(x).strip()}
    if clean:
        BOT_NAMES = clean
    if owner_name:
        OWNER_NAME = str(owner_name).strip()


def bot_alt() -> str:
    """机器人的名字正则分支（长名字优先，避免被短名字吃掉）。"""
    items = sorted(BOT_NAMES, key=len, reverse=True)
    return "|".join(re.escape(x) for x in items) or "铃光"


def owner_alt() -> str:
    """主人的正则分支：主人 / 配置的主人名。"""
    items = ["主人"]
    if OWNER_NAME:
        items.insert(0, OWNER_NAME)
    return "|".join(re.escape(x) for x in items)


def fill(pattern: str) -> str:
    """把 {BOT} / {OWNER} 换成当前名字。"""
    return (
        str(pattern)
        .replace("{BOT}", bot_alt())
        .replace("{OWNER}", owner_alt())
    )


__all__ = ["BOT_NAMES", "OWNER_NAME", "set_names", "bot_alt", "owner_alt", "fill"]
