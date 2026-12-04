"""记忆分级（0~5）与复习间隔。

## 为什么要有 level

`importance` 是模型随手给的连续小数，0.62 和 0.64 的差别没有意义，但排序、
衰减、复习都需要一个**稳定的档位**。level 就是那个档位。

## 谁说了算

- 模型或主人明确给了 level（`level_by` = llm / owner）→ **以它为准**，不再推导；
- 没给（level=0 或 level_by=rule）→ 按 importance + 类型规则推导，存 `level_by=rule`。

## 档位含义

0 不可忘 1 随口 2 细节 3 平常事实 4 在意的事 5 关键
"""
from __future__ import annotations

from typing import Any

LEVEL_MIN, LEVEL_MAX = 0, 5
LEVEL_CN = {0: "不可忘", 1: "随口", 2: "细节", 3: "平常", 4: "在意", 5: "关键"}

# 复习间隔（天）：普通记忆按档位定期回访
REVIEW_DAYS = {0: 60, 1: 1, 2: 3, 3: 7, 4: 21, 5: 60}

# 规则表：key 是标签，值是调整方式
FLOOR = {"identity": 4}          # 身份类，最低 4
CAP = {"transient": 1, "routine": 2}  # 随口/日常，最高 1~2
BOOST = {"promise": 1, "user_stress": 1, "emotion_high": 1}  # 各 +1（可叠加）
HARD = {"milestone": 5}          # 里程碑，直接 5

_MILESTONE_WORDS = ("第一次", "纪念日", "诞生", "一周年", "半周年", "里程碑")
_ROUTINE_WORDS = ("每天", "每次", "每周", "日常", "照例", "总是", "一直")


def guess_by_importance(importance: float) -> int:
    """没有别的线索时，按重要度猜一档。"""
    try:
        imp = float(importance or 0.5)
    except (TypeError, ValueError):
        imp = 0.5
    if imp >= 0.85:
        return 5
    if imp >= 0.65:
        return 4
    if imp >= 0.45:
        return 3
    if imp >= 0.30:
        return 2
    return 1


def tags_of(
    *,
    nature: str = "",
    mtype: str = "",
    subtype: str = "",
    emotion: str = "",
    emotion_intensity: float = 0.0,
    content: str = "",
) -> set[str]:
    """把现有分类字段翻成分级标签。"""
    tags: set[str] = set()
    nature = str(nature or "")
    mtype = str(mtype or "")
    subtype = str(subtype or "")
    text = str(content or "")

    if mtype == "command" and subtype == "rule":
        tags.add("identity")
    if nature == "promise" or mtype == "promise":
        tags.add("promise")
    if nature == "emotion":
        tags.add("user_stress")
    try:
        if float(emotion_intensity or 0) >= 0.7 and emotion not in ("", "neutral"):
            tags.add("emotion_high")
    except (TypeError, ValueError):
        pass
    if mtype == "smalltalk" or nature in ("joke", "tease"):
        tags.add("transient")
    if subtype == "routine" or any(w in text for w in _ROUTINE_WORDS):
        tags.add("routine")
    if any(w in text for w in _MILESTONE_WORDS):
        tags.add("milestone")
    return tags


def derive(
    *,
    importance: float = 0.5,
    nature: str = "",
    mtype: str = "",
    subtype: str = "",
    emotion: str = "",
    emotion_intensity: float = 0.0,
    content: str = "",
) -> tuple[int, str]:
    """推导档位，返回 (level, 理由)。

    顺序固定：底分 → 加成 → 封顶 → 保底 → 硬定 → 夹紧。
    （保底放封顶之后：身份的「至少 4」比「随口最多 1」优先）
    """
    base = guess_by_importance(importance)
    tags = tags_of(
        nature=nature, mtype=mtype, subtype=subtype,
        emotion=emotion, emotion_intensity=emotion_intensity, content=content,
    )
    reasons = [f"重要度 {float(importance or 0.5):.2f}→{base}"]

    boost = sum(BOOST.get(t, 0) for t in tags)
    if boost:
        base += boost
        reasons.append(f"加成 {[t for t in tags if t in BOOST]}+{boost}")

    caps = [CAP[t] for t in tags if t in CAP]
    if caps:
        base = min(base, min(caps))
        reasons.append(f"封顶 {min(caps)}")

    floors = [FLOOR[t] for t in tags if t in FLOOR]
    if floors:
        base = max(base, max(floors))
        reasons.append(f"保底 {max(floors)}")

    hards = [HARD[t] for t in tags if t in HARD]
    if hards:
        base = max(base, max(hards))
        reasons.append(f"硬定 {max(hards)}")

    level = max(LEVEL_MIN, min(LEVEL_MAX, int(base)))
    return level, " / ".join(reasons)


def review_interval_days(level: int) -> int:
    try:
        return int(REVIEW_DAYS.get(int(level), 7))
    except (TypeError, ValueError):
        return 7


def next_review_at(level: int, now: float) -> float:
    return float(now) + review_interval_days(level) * 86400.0


def level_cn(level: Any) -> str:
    try:
        return LEVEL_CN.get(int(level), str(level))
    except (TypeError, ValueError):
        return str(level)


__all__ = [
    "LEVEL_MIN",
    "LEVEL_MAX",
    "LEVEL_CN",
    "REVIEW_DAYS",
    "FLOOR",
    "CAP",
    "BOOST",
    "HARD",
    "guess_by_importance",
    "tags_of",
    "derive",
    "review_interval_days",
    "next_review_at",
    "level_cn",
]
