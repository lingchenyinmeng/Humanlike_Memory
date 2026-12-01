"""Human-like Memory · 定性（这句话是什么意思）。

十类主标签 + 三个辅助维度：
  nature       fact / question / request / promise / praise / tease / blame / scold / emotion / joke
  tone         亲昵 affectionate / 中性 neutral / 调侃 playful / 冷淡 cold / 生气 angry / 委屈 hurt / 撒娇 coy
  intensity    0-1
  target       me（她）/ owner / other / self（说话人自己）

判定顺序：
  ① 预处理：抽掉引号内容、识别否定、识别转述
  ② 对象：这句话在说谁（自嘲 / 她 / 主人 / 别人）
  ③ 黑名单（真骂实词）→ 直接 scold
  ④ 白名单（笨办法/嘴笨…）→ 直接 fact
  ⑤ 打分：每类累加，取最高；分差不够就降置信
  ⑥ 语气修正：软语气 → 亲昵/调侃；硬语气 → 生气、强度↑
  ⑦ 定档：>=0.7 定型；0.6-0.7 缓冲；<0.6 交模型或问主人

纯正则，不花钱。拿不准的交给 LLM 兜底（见 core/emotion.py 与 main._classify_pending）。
"""
from __future__ import annotations

import re

from . import names

MARGIN = 0.08          # 第一和第二名分差小于它就降置信
NATURE_CN = {
    "fact": "陈述",
    "question": "提问",
    "request": "嘱托",
    "promise": "承诺",
    "praise": "夸奖",
    "tease": "调侃",
    "blame": "批评",
    "scold": "真骂",
    "emotion": "情绪",
    "joke": "玩笑",
    "joke_guess": "多半是玩笑",
}

# 亲昵/自嘲：里面有「笨/傻」但不是在骂人（白名单，命中直接陈述）
BENIGN_PHRASES = (
    r"笨办法|笨方法|笨手笨脚|嘴笨|手笨|傻笑|装傻|犯傻|笨了点|傻乎乎的|傻乎乎"
)
# 亲昵称呼里的「小笨蛋/小傻瓜」：是调侃，不是骂也不是陈述
AFFECTION_NICK = r"小笨蛋|小傻瓜"
# 真骂实词：白名单只在没有这些词时才生效
HARD_INSULT = r"傻[逼b屄]|蠢货|废物|垃圾|白痴|智障|没用的东西|恶心|你他妈|他妈|妈的"
# 软语气 / 硬语气
SOFT_PARTICLES = r"呀|呢|嘛|哦|啦|噢|嗷|呐|～|~"
HARD_PARTICLES = r"啊|！|!|滚|闭嘴"
INSULT_WORDS = r"蠢|笨|傻|废物|没用|垃圾|白痴|智障|啰嗦|烦人"

_QUOTE_RE = re.compile(r'[「『“"][^」』”"]{0,80}[」』”"]')
_NEG_RE = re.compile(r"(?:没|不|别|不是|从没|哪有)[^。！？]{0,6}(?:骂|凶|怪|说)")
_REPORT_RE = re.compile(r"(?:他|她|对方|那人|别人)(?:说|讲|问|骂|嫌)")
_SELF_INSULT_RE = re.compile(r"^我(?:真|太|好|又|怎么)?(?:笨|傻|蠢|没用)")


def _me_insult_re() -> re.Pattern:
    from . import names

    return re.compile(
        rf"(?:你|{names.bot_alt()})[^。！？]{{0,8}}(?:蠢|笨|傻|废|没用|垃圾|白痴|智障)"
    )


def _owner_re() -> re.Pattern:
    from . import names

    return re.compile(names.owner_alt())


def _prep(text: str) -> tuple[str, bool, bool, bool]:
    """(去引号后的文本, 有引用, 有否定, 有转述)"""
    t = str(text or "").strip()
    quoted = bool(_QUOTE_RE.search(t))
    t2 = _QUOTE_RE.sub("⟦引⟧", t) if quoted else t
    negated = bool(_NEG_RE.search(t2))
    reported = bool(_REPORT_RE.search(t2))
    return t2, quoted, negated, reported


def detect_target(text: str) -> str:
    """这句话在对谁说：self 自嘲 / me 她 / owner 主人 / other 别人。"""
    t = str(text or "")
    if _SELF_INSULT_RE.search(t) or re.search(r"我(?:真|太|好)(?:笨|傻|蠢)", t):
        return "self"
    if _me_insult_re().search(t):
        return "me"
    if _owner_re().search(t):
        return "owner"
    return "other"


def _scores(t: str, target: str) -> dict[str, float]:
    """逐类打分，返回 {nature: score}。"""
    s: dict[str, float] = {}

    def add(k: str, v: float) -> None:
        s[k] = s.get(k, 0.0) + v

    # 骂 / 批评 / 调侃
    if re.search(HARD_INSULT, t):
        add("scold", 0.85)
    elif re.search(BENIGN_PHRASES, t):
        add("fact", 0.72)                 # 白名单优先：笨办法/嘴笨 这类
    elif re.search(AFFECTION_NICK, t):
        add("tease", 0.70)                # 小笨蛋/小傻瓜：亲昵地损
    elif re.search(INSULT_WORDS, t):
        if target == "self":
            add("emotion", 0.62)          # 自嘲
        elif target == "me":
            if re.search(HARD_PARTICLES, t):
                add("scold", 0.78)        # 「你真笨啊」「你真笨！」
            elif re.search(SOFT_PARTICLES, t) or re.search(r"宝贝|宝宝|乖乖", t):
                add("tease", 0.68)        # 「你真笨呀」
            else:
                add("blame", 0.62)        # 光秃秃的「你真笨」
        else:
            add("blame", 0.55)

    # 指出问题（不带脏字）→ 批评
    if re.search(r"(?:做错|搞错|弄错|不该|不应该|没做好|又忘|怎么回事|这次不行|下次注意)", t):
        add("blame", 0.66)

    if re.search(
        r"哈哈|233|笑死|逗你|狗头|😂|🤣|😆|你猜|真的假的|绝了|离谱|调侃|(?<![不别])开玩笑|草(?![莓])",
        t,
    ):
        add("joke", 0.75)
    if re.search(r"(?:记得|以后|每次|不许|不准|必须|帮我|给我|别|要一直|从现在起)", t):
        add("request", 0.70)
    if re.search(rf"(?:我|{names.bot_alt()})[^。！？]{{0,6}}(?:答应|承诺|说好|保证|一定)(?:你|以后|要|会)", t):
        add("promise", 0.72)
    if re.search(
        rf"(?:你|{names.bot_alt()}|她)[^。！？]{{0,10}}(?:真|太|挺|好|很|最)*(?:可爱|厉害|聪明|好看|棒|优秀|靠谱|乖|真好|真行)",
        t,
    ):
        add("praise", 0.72)
    if re.search(
        r"(?:^我|我有点|我好|我今天|我最近|今天|最近)[^。！？]{0,8}(?:累|困|难过|开心|烦|委屈|生气|害怕|崩溃|想哭|高兴|爽)",
        t,
    ):
        add("emotion", 0.72)
    # 带骂词时不按提问算（「宝贝你真笨呢」是调侃，不是问句）
    if not re.search(INSULT_WORDS, t) and re.search(
        r"[？?]|吗[。！!]*$|呢[。！!]*$|怎么|为什么|是不是|能不能|要不要|怎么办", t
    ):
        add("question", 0.70)
    return s


def _tone(t: str, nature: str) -> str:
    if nature in ("tease", "praise"):
        return "affectionate"
    if nature == "scold":
        return "angry"
    if nature == "blame":
        return "cold" if re.search(SOFT_PARTICLES, t) else "neutral"
    if nature == "emotion":
        if re.search(r"难过|委屈|想哭|伤心|孤独", t):
            return "hurt"
        if re.search(SOFT_PARTICLES, t):
            return "coy"
        return "neutral"
    if nature == "joke":
        return "playful"
    return "neutral"


def _intensity(t: str, nature: str) -> float:
    base = {
        "scold": 0.60, "blame": 0.40, "tease": 0.30, "praise": 0.50,
        "emotion": 0.50, "joke": 0.45,
    }.get(nature, 0.30)
    if re.search(HARD_PARTICLES, t):
        base += 0.25
    if re.search(SOFT_PARTICLES, t):
        base -= 0.15
    if re.search(r"真的|非常|特别|太|超|最", t):
        base += 0.10
    return round(max(0.0, min(1.0, base)), 2)


def _evidence(t: str) -> str:
    """命中的关键词附近截一段，方便复盘。"""
    for pat in (HARD_INSULT, BENIGN_PHRASES, INSULT_WORDS):
        try:
            m = re.search(pat, t)
        except re.error:
            continue
        if m:
            start = max(0, m.start() - 6)
            end = min(len(t), m.end() + 6)
            return t[start:end].strip()[:60]
    return ""


def classify_raw(text: str, *, mtype: str = "") -> dict:
    """规则判定，返回 dict：nature / conf / tone / intensity / target / quoted / negated / reason / evidence。"""
    t, quoted, negated, reported = _prep(text)
    if not t:
        return {
            "nature": "fact", "conf": 0.55, "tone": "neutral", "intensity": 0.0,
            "target": "other", "quoted": False, "negated": False,
            "reason": "空文本", "evidence": "",
        }
    target = detect_target(t)
    hard = bool(re.search(HARD_INSULT, t))

    # 纯引用/纯转述（去掉引号后没别的内容）→ 陈述
    stripped = t.replace("⟦引⟧", "").strip(" ，。！？、,.:;")
    if quoted and not stripped:
        return {
            "nature": "fact", "conf": 0.62, "tone": "neutral", "intensity": 0.0,
            "target": target, "quoted": True, "negated": negated,
            "reason": "整句都是引用/转述，不参与定性", "evidence": "",
        }
    # 否定：「我没骂你」「别骂了」不是在骂
    if negated and not hard:
        return {
            "nature": "fact", "conf": 0.62, "tone": "neutral", "intensity": 0.0,
            "target": target, "quoted": quoted, "negated": True,
            "reason": "否定句，不是在骂", "evidence": "",
        }

    s = _scores(t, target)
    if not s:
        return {
            "nature": "fact", "conf": 0.60, "tone": "neutral", "intensity": 0.0,
            "target": target, "quoted": False, "negated": False,
            "reason": "没有命中任何定性规则", "evidence": "",
        }

    ranked = sorted(s.items(), key=lambda kv: -kv[1])
    nature, score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    margin = score - second
    conf = min(0.95, score)
    if margin < MARGIN:
        conf = max(0.55, conf - 0.10)
    return {
        "nature": nature,
        "conf": round(conf, 2),
        "tone": _tone(t, nature),
        "intensity": _intensity(t, nature),
        "target": target,
        "quoted": False,
        "negated": False,
        "reason": f"命中「{nature}」（{score:.2f}，第二名差 {margin:.2f}）",
        "evidence": _evidence(t) if nature in ("scold", "joke", "tease", "blame") else "",
    }


# mtype → nature 基调（mtype 是"在说什么"，nature 是"什么语气"）
MTYPE_NATURE: dict[str, str] = {
    "praise": "praise",
    "blame": "blame",
    "command": "request",
    "promise": "promise",
    "emotion": "emotion",
    "request": "question",
    "fact": "fact",
    "smalltalk": "fact",
}

# 这些是"语气"，置信够高时能盖过 mtype 基调
_TONE_NATURES = {"joke", "scold", "tease", "praise", "blame", "emotion"}


def resolve_full(mtype: str, text: str) -> dict:
    """完整定性：mtype 基调 + 规则细化，返回带 meta 的 dict。"""
    base = MTYPE_NATURE.get(str(mtype or ""), "fact")
    r = classify_raw(text, mtype=str(mtype or ""))
    raw = r["nature"]
    conf = r["conf"]
    meta = {
        "tone": r["tone"],
        "intensity": r["intensity"],
        "target": r["target"],
        "quoted": r["quoted"],
        "negated": r["negated"],
    }
    if raw in _TONE_NATURES and conf >= 0.65:
        reason = f"正文有「{raw}」语气（置信 {conf:.2f}），盖过 mtype={mtype} 的基调「{base}」"
        if r["evidence"]:
            reason += f"；触发片段：{r['evidence']}"
        r.update(nature=raw, reason=reason)
        r["meta"] = meta
        return r
    reason = f"没命中明显语气，按 mtype={mtype} 的基调定为「{base}」"
    r.update(nature=base, conf=max(conf, 0.72), reason=reason, evidence="")
    if base in ("blame", "tease") and meta["intensity"] == 0.0:
        meta["intensity"] = _intensity(str(text or ""), base)
        meta["tone"] = _tone(str(text or ""), base)
    r["meta"] = meta
    return r


def resolve_nature(mtype: str, text: str) -> tuple[str, float, str, str]:
    """兼容老调用：返回 (nature, conf, reason, evidence)。"""
    r = resolve_full(mtype, text)
    return r["nature"], r["conf"], r["reason"], r["evidence"]


def classify_nature(text: str) -> tuple[str, float]:
    """兼容老调用：只按正文判 (nature, conf)。"""
    r = classify_raw(text)
    return r["nature"], r["conf"]


def to_tier(nature: str, conf: float) -> tuple[str, str, bool]:
    """映射成三档：(最终 nature, 来源标记, 是否要问主人)。"""
    if conf >= 0.70:
        return nature, "rule", False
    if conf >= 0.60:
        if nature == "joke":
            return "joke_guess", "assume", False
        return nature, "assume", False
    return "", "uncertain", True


def apply_history(
    nature: str, conf: float, history: list[dict]
) -> tuple[str, float, str]:
    """用历史修正定性。返回 (nature, conf, source)。"""
    if not history:
        return nature, conf, ""
    same = [h for h in history if str(h.get("nature") or "") == nature]
    if same and conf < 0.70:
        return nature, max(conf, 0.75), "history"
    if conf < 0.60:
        best = max(history, key=lambda h: float(h.get("nature_conf") or 0))
        hn = str(best.get("nature") or "")
        if hn and hn != "joke_guess":
            return hn, 0.62, "history_assume"
    return nature, conf, ""


__all__ = [
    "MARGIN",
    "NATURE_CN",
    "MTYPE_NATURE",
    "BENIGN_PHRASES",
    "HARD_INSULT",
    "SOFT_PARTICLES",
    "HARD_PARTICLES",
    "classify_raw",
    "classify_nature",
    "resolve_full",
    "resolve_nature",
    "to_tier",
    "apply_history",
    "detect_target",
]
