"""Human-like Memory · 注入器：把记忆整理成一段话塞进上下文。

三条规矩：
1. **带时间锚点**——每条都写「X 天前」，否则模型会把旧事当成现在
2. **按性质分类**——规矩、教导、约定、态度各归各的，不混成一坨
3. **红线**——群聊里一个字都不许带出「与主人的私聊」和「私密性」内容
"""
from __future__ import annotations

import time
from datetime import date
from typing import Any

from .models import Atom, AtomStatus


def human_age(ts: float, now: float | None = None) -> str:
    """把时间戳变成「刚刚 / 3 分钟前 / 昨天 / 上个月」这种人话。

    越近说得越细，越远说得越粗——跟人回忆的方式一样。
    """
    now = now or time.time()
    ts = float(ts or now)
    delta = max(0.0, now - ts)
    if delta < 180:
        return "刚刚"
    if delta < 3600:
        return f"{max(1, int(delta // 60))} 分钟前"

    try:
        d0 = date.fromtimestamp(ts)
        d1 = date.fromtimestamp(now)
        day_diff = (d1 - d0).days
    except (OSError, OverflowError, ValueError):
        day_diff = int(delta // 86400)

    if day_diff == 0:
        if delta < 6 * 3600:
            return f"{max(1, int(delta // 3600))} 小时前"
        hour = time.localtime(ts).tm_hour
        part = (
            "凌晨" if hour < 6 else "早上" if hour < 11 else "中午"
            if hour < 13 else "下午" if hour < 18 else "晚上"
        )
        return f"今天{part}"
    if day_diff == 1:
        return "昨天"
    if day_diff == 2:
        return "前天"
    if day_diff < 7:
        return f"{day_diff} 天前"
    if day_diff < 15:
        return "上周"
    if day_diff < 60:
        return f"{day_diff // 7} 周前"
    if day_diff < 365:
        return f"{day_diff // 30} 个月前"
    years = day_diff // 365
    return "去年" if years == 1 else f"{years} 年前"


def time_bucket(ts: float, now: float | None = None) -> str:
    """把时间粗分成几档，用来给记忆分组。"""
    now = now or time.time()
    ts = float(ts or now)
    delta = max(0.0, now - ts)
    if delta < 300:
        return "刚刚"
    try:
        day_diff = (date.fromtimestamp(now) - date.fromtimestamp(ts)).days
    except (OSError, OverflowError, ValueError):
        day_diff = int(delta // 86400)
    if day_diff == 0:
        return "今天"
    if day_diff == 1:
        return "昨天"
    if day_diff <= 7:
        return "前几天"
    return "更早"


TIME_BUCKET_ORDER = ("刚刚", "今天", "昨天", "前几天", "更早")


def normalize_text(text: str, *, is_group: bool = False) -> str:
    """把记忆里的名字换成人称：她自己 →「我」，主人 → 私聊「你」/ 群聊「主人」。

    记忆是第三者视角写的（「某某说机器人的生日是某月某日」），
    直接塞给模型，她会当成别人的事、还会用第三人称称呼正在说话的人。
    换算后人称和注入说明一致：「我」= 她自己，「你」= 正在跟她说话的人。
    """
    from . import names  # 延迟导入，避免循环

    t = str(text or "")
    if not t:
        return t
    for n in sorted(names.bot_names(), key=len, reverse=True):
        if n and n in t:
            t = t.replace(n, "我")
    owner_to = "主人" if is_group else "你"
    for n in sorted(names.owner_names(), key=len, reverse=True):
        if n and n != owner_to and n in t:
            t = t.replace(n, owner_to)
    return t


def format_atom(
    atom: Atom,
    now: float | None = None,
    *,
    is_group: bool = False,
    normalize: bool = True,
    date_hint: bool = True,
) -> str:
    """一条记忆 → 一行带时间锚点的文本。"""
    now = now or time.time()
    when = time.strftime("%m-%d %H:%M", time.localtime(atom.create_time or now))
    age = human_age(atom.create_time, now)
    raw_content = str(atom.content or "")
    content = normalize_text(raw_content, is_group=is_group) if normalize else raw_content
    # content 里已经写了说话人，就别再加一遍
    raw_who = str(atom.who_name or "")
    who_name = normalize_text(raw_who, is_group=is_group) if normalize else raw_who
    who = f"{who_name}：" if who_name and not content.startswith(who_name) else ""
    nature = {
        "joke": "玩笑", "joke_guess": "多半是玩笑", "scold": "真骂", "blame": "批评",
        "tease": "调侃", "praise": "夸奖", "request": "嘱托", "promise": "承诺",
        "question": "提问", "emotion": "情绪", "fact": "",
    }.get(atom.nature or "", "")
    emo_cn = ""
    try:
        emo = str(getattr(atom, "emotion", "") or "")
        if emo and emo != "neutral":
            from .emotion import emotion_cn as _emo_cn

            emo_cn = _emo_cn(emo)
    except Exception:
        emo_cn = ""
    parts = [p for p in (nature, emo_cn) if p]
    tag = f"（{'·'.join(parts)}）" if parts else ""
    dnote = ""
    if date_hint:
        try:
            from .activation import date_note

            dnote = date_note(raw_content, atom.create_time or now, now)
        except Exception:
            dnote = ""
    return f"- {who}{content}{dnote}{tag}  — {when}（{age}）"


class Injector:
    """把记忆整理成注入文本。"""

    def __init__(self, config: dict | None = None):
        self.config = config or {}
        # 上一轮真正拼进文本的原子 id（注入游标用）
        self.last_rendered_ids: list[int] = []

    @staticmethod
    def _format_tones(
        tones: list[dict], *, limit: int = 200, me_name: str = "我"
    ) -> str:
        """底色段：「我」对别人是什么感受。

        单独成段、排在最前、独占 200 字额度——它影响的是语气，
        不是事实，所以不跟事件记忆抢位置。
        """
        if not tones:
            return ""
        rows = []
        used = 0
        for t in tones:
            name = str(t.get("name") or t.get("b_id") or "").strip()
            tone = str(t.get("tone") or "").strip()
            if not name or not tone:
                continue
            rtype = str(t.get("rel_type") or "").strip()
            label = f"{name}（{rtype}）" if rtype else name
            line = f"- {label}：{tone}"
            if used + len(line) > limit:
                break
            rows.append(line)
            used += len(line) + 1
        if not rows:
            return ""
        return (
            "[你的人际关系]\n"
            f"（「我」是{me_name}，下面是{me_name}对各人的真实感受）\n"
            + "\n".join(rows)
            + "\n[这些只是你自己的底色，别复述，也别主动说出来；影响语气就行。]"
        )

    def build(
        self,
        atoms: list[Atom],
        *,
        is_group: bool = False,
        owner_id: str = "",
        max_chars: int = 400,
        tones: list[dict] | None = None,
        total_atoms: int = 0,
    ) -> str:
        """生成注入文本。空列表返回空串。

        tones 是「我」对别人的底色，单独成段插在最前面。
        """
        now = time.time()
        cold = float(self.config.get("dormant_recall_penalty", 0.3) or 0.3)
        norm = bool(self.config.get("normalize_names", True))
        use_levels = bool(self.config.get("levels_enabled", True))
        self.last_rendered_ids = []

        def fmt(a: Atom) -> str:
            self.last_rendered_ids.append(int(getattr(a, "atom_id", 0) or 0))
            return format_atom(a, now, is_group=is_group, normalize=norm)

        def rank(items: list[Atom]) -> list[Atom]:
            """同段内按「档位高→时间新」排，档位一样再看时间。"""
            if not use_levels:
                return sorted(items, key=lambda x: float(x.create_time or 0), reverse=True)
            return sorted(
                items,
                key=lambda x: (
                    int(getattr(x, "level", 0) or 0),
                    float(x.create_time or 0),
                ),
                reverse=True,
            )

        rules: list[Atom] = []
        teachings: list[Atom] = []
        promises: list[Atom] = []
        praise = blame = 0
        extras: list[Atom] = []

        for atom in atoms or []:
            # 来源不明的（迁移老数据，连是群还是私聊都不知道）不进注入。
            # 宁可少记，也不把「不知道谁对谁说」的东西塞进上下文。
            if (atom.source or "") == "unknown":
                continue
            # 红线：群聊里剔掉主人私聊和私密内容
            if is_group:
                if atom.with_owner:
                    continue
                if (atom.privacy or "") == "sensitive":
                    continue
            # 待定的只在同人检索时用，不主动进注入
            if atom.status == AtomStatus.DORMANT.value:
                continue
            if atom.mtype == "command":
                if atom.subtype == "rule":
                    rules.append(atom)
                elif atom.subtype == "teaching":
                    teachings.append(atom)
                # action（一次性任务）不进长期记忆
            elif atom.mtype == "promise":
                promises.append(atom)
            elif atom.mtype == "praise":
                praise += 1
            elif atom.mtype == "blame":
                blame += 1
            else:
                extras.append(atom)

        lines: list[str] = []
        if rules:
            lines.append("主人定下的规矩（要一直守）：")
            lines.extend(fmt(a) for a in rank(rules)[:5])
        if teachings:
            lines.append("你被教过该怎么说：")
            lines.extend(fmt(a) for a in rank(teachings)[:3])
        if promises:
            lines.append("你们之间有过这些约定：")
            lines.extend(fmt(a) for a in rank(promises)[:3])
        if praise or blame:
            lines.append(f"他对你的态度：夸过 {praise} 次、批评过 {blame} 次")
        grouped = False
        if extras:
            items = rank(extras)[:6]
            grouped = bool(self.config.get("time_group", True)) and len(items) >= 2
            if grouped:
                buckets: dict[str, list[Atom]] = {}
                for a in items:
                    buckets.setdefault(time_bucket(a.create_time, now), []).append(a)
                lines.append("最近的事（按发生时间分组）：")
                for key in TIME_BUCKET_ORDER:
                    got = buckets.get(key)
                    if got:
                        lines.append(f"〔{key}〕")
                        lines.extend(fmt(a) for a in rank(got))
            else:
                lines.append("最近的事：")
                lines.extend(fmt(a) for a in items)

        tone_block = self._format_tones(
            tones or [], me_name=str(self.config.get("bot_name") or "我")
        )

        if not lines and not tone_block:
            return ""

        head = (
            "[你记得的事]\n"
            f"（现在是 {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}，"
            "下面都发生在过去）\n"
            + (
                f"（你一共存了 {int(total_atoms)} 段记忆，这里只挑跟此刻最相关的几条；"
                "看着少是正常的，不是没存进去。查总数用 memory_status）\n"
                if int(total_atoms or 0) > 0
                else ""
            )
            + (
                "（按时间分组：「刚刚/今天」是刚发生的，「更早」是以前的；"
                "别把很久以前的事当成刚发生的）\n"
                if grouped
                else ""
            )
            + "注：下面记忆里的「我」= 你自己，「你」= 正在跟你说话的人；"
            "名字已经换成「我/你」，别用第三人称称呼自己或对方。\n"
            "（一段记忆里可能有好几个人的话，按句子看是谁在说，"
            "别把引号里的整句都当成对方说的。）\n"
        )
        tail = "\n[这些是背景，别机械复述，也别说「我记得」「你说过」；自然用。]"
        body = head + "\n".join(lines) + tail
        if len(body) > max_chars:
            cut = body[: max_chars - 1]
            # 尽量在整行处截断，别把一句话切一半
            nl = cut.rfind("\n")
            if nl > len(cut) // 2:
                cut = cut[:nl]
            body = cut + "\n…]"
        # 底色排最前，单独占额度，不跟事件记忆抢
        if tone_block:
            return tone_block + "\n\n" + body if body else tone_block
        return body


__all__ = [
    "Injector",
    "format_atom",
    "human_age",
    "time_bucket",
    "TIME_BUCKET_ORDER",
]
