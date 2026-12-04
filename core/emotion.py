"""Human-like Memory · 情绪库与情绪判定。

40 条预置情绪（可按 Ekman 六类归组），每条带 valence / arousal / 触发词。
判定：关键词打分 + nature 交叉校验 + valence/arousal 校验；拿不准的交给 LLM 兜底。

一条记忆的情绪要区分「是谁的」：
  who = me（她自己的）/ owner / other / group
"""
from __future__ import annotations

import re

from . import names

# code, 中文, 归属基本情绪, valence(-1..1), arousal(0..1), 触发词
EMOTIONS: list[dict] = [
    # 快乐
    {"code": "joy", "name": "快乐", "parent": "joy", "valence": 0.8, "arousal": 0.6,
     "keywords": ["开心", "高兴", "快乐", "太好了", "真棒", "幸福", "乐死", "好玩", "有趣", "舒服"]},
    {"code": "excitement", "name": "兴奋", "parent": "joy", "valence": 0.8, "arousal": 0.9,
     "keywords": ["兴奋", "激动", "等不及", "迫不及待", "上头"]},
    {"code": "contentment", "name": "满足", "parent": "joy", "valence": 0.6, "arousal": 0.3,
     "keywords": ["满足", "知足", "够了", "挺好", "不错"]},
    {"code": "affection", "name": "温暖", "parent": "joy", "valence": 0.7, "arousal": 0.4,
     "keywords": ["温暖", "贴心", "惦记", "心疼你", "抱抱", "喜欢", "可爱", "抱", "贴贴", "宝贝", "亲亲", "宠"]},
    {"code": "amusement", "name": "好笑", "parent": "joy", "valence": 0.7, "arousal": 0.6,
     "keywords": ["好笑", "哈哈", "笑死", "逗", "段子", "233", "笑", "梗"]},
    {"code": "pride", "name": "得意", "parent": "joy", "valence": 0.7, "arousal": 0.6,
     "keywords": ["得意", "骄傲", "自豪", "厉害吧", "我做到", "搞定", "成功", "做到"]},
    {"code": "relief", "name": "安心", "parent": "joy", "valence": 0.6, "arousal": 0.3,
     "keywords": ["安心", "放心", "松口气", "还好", "没事就好"]},
    {"code": "gratitude", "name": "感激", "parent": "joy", "valence": 0.7, "arousal": 0.4,
     "keywords": ["谢谢", "感谢", "感激", "多亏", "麻烦你了", "麻烦你", "谢谢你"]},
    {"code": "hope", "name": "期待", "parent": "joy", "valence": 0.5, "arousal": 0.5,
     "keywords": ["期待", "盼着", "希望", "等不及见", "下次", "盼", "想见", "等不及"]},
    # 悲伤
    {"code": "sadness", "name": "悲伤", "parent": "sadness", "valence": -0.7, "arousal": 0.3,
     "keywords": ["难过", "伤心", "想哭", "悲痛", "心碎"]},
    {"code": "loneliness", "name": "孤独", "parent": "sadness", "valence": -0.6, "arousal": 0.3,
     "keywords": ["孤独", "一个人", "没人", "冷清", "空落落"]},
    {"code": "disappointment", "name": "失落", "parent": "sadness", "valence": -0.6, "arousal": 0.4,
     "keywords": ["失望", "失落", "没劲", "白高兴", "落空", "白忙", "没干成", "没做好", "算了"]},
    {"code": "hurt", "name": "委屈", "parent": "sadness", "valence": -0.7, "arousal": 0.5,
     "keywords": ["委屈", "冤枉", "凭什么", "我又没", "被误解"]},
    {"code": "guilt", "name": "愧疚", "parent": "sadness", "valence": -0.5, "arousal": 0.5,
     "keywords": ["对不起", "抱歉", "愧疚", "内疚", "是我不好", "我错了", "怪我"]},
    {"code": "shame", "name": "羞耻", "parent": "sadness", "valence": -0.6, "arousal": 0.6,
     "keywords": ["丢人", "羞", "不好意思", "没脸", "尴尬死"]},
    {"code": "regret", "name": "后悔", "parent": "sadness", "valence": -0.5, "arousal": 0.5,
     "keywords": ["后悔", "早知道", "不该", "要是当时"]},
    {"code": "missing", "name": "想念", "parent": "sadness", "valence": -0.3, "arousal": 0.5,
     "keywords": ["想你", "想念", "想见", "好久不见", "惦记"]},
    # 愤怒
    {"code": "anger", "name": "愤怒", "parent": "anger", "valence": -0.8, "arousal": 0.8,
     "keywords": ["生气", "愤怒", "火大", "混蛋", "气死", "过分"]},
    {"code": "annoyance", "name": "烦躁", "parent": "anger", "valence": -0.6, "arousal": 0.7,
     # 单字「烦 / 吵 / 闹」命中率太差（"改掉毛病""凑热闹"都会被算成烦躁），必须带上下文
     "keywords": ["烦躁", "烦死", "好烦", "很烦", "真烦", "烦人", "烦不烦", "别烦", "嫌烦",
                  "闹心", "别闹", "吵死", "太吵", "吵得", "受不了", "又来了"]},
    {"code": "resentment", "name": "怨气", "parent": "anger", "valence": -0.6, "arousal": 0.5,
     "keywords": ["凭什么", "明明", "偏心", "不公平", "总是我"]},
    {"code": "jealousy", "name": "嫉妒", "parent": "anger", "valence": -0.5, "arousal": 0.6,
     "keywords": ["嫉妒", "吃醋", "酸", "凭什么他", "眼红"]},
    {"code": "contempt", "name": "不屑", "parent": "anger", "valence": -0.5, "arousal": 0.5,
     "keywords": ["不屑", "也就那样", "算了吧", "瞧不上", "切"]},
    # 恐惧
    {"code": "fear", "name": "恐惧", "parent": "fear", "valence": -0.8, "arousal": 0.8,
     "keywords": ["害怕", "恐惧", "吓死", "不敢", "恐怖", "怕", "吓"]},
    {"code": "anxiety", "name": "焦虑", "parent": "fear", "valence": -0.6, "arousal": 0.7,
     "keywords": ["焦虑", "慌", "紧张", "睡不着", "压力大", "急死"]},
    {"code": "worry", "name": "担心", "parent": "fear", "valence": -0.4, "arousal": 0.6,
     "keywords": ["担心", "怕你", "别出事", "注意安全", "小心", "要不要紧", "别太", "当心"]},
    {"code": "insecurity", "name": "不安", "parent": "fear", "valence": -0.5, "arousal": 0.6,
     "keywords": ["不安", "心里没底", "不确定", "会不会", "是不是不"]},
    # 惊讶
    {"code": "surprise", "name": "惊讶", "parent": "surprise", "valence": 0.0, "arousal": 0.8,
     "keywords": ["惊讶", "没想到", "居然", "竟然", "真的假的", "天啊"]},
    {"code": "confusion", "name": "困惑", "parent": "surprise", "valence": 0.0, "arousal": 0.5,
     "keywords": ["困惑", "不懂", "啥意思", "没听懂", "想不通", "搞不明白", "奇怪"]},
    # 厌恶
    {"code": "disgust", "name": "厌恶", "parent": "disgust", "valence": -0.8, "arousal": 0.6,
     "keywords": ["恶心", "讨厌", "厌恶", "受不了", "反胃"]},
    # 复合
    {"code": "fatigue", "name": "疲惫", "parent": "other", "valence": -0.3, "arousal": 0.2,
     "keywords": ["累", "困", "疲", "没力气", "撑不住", "熬夜", "没睡", "没精神", "犯困"]},
    {"code": "calm", "name": "平静", "parent": "other", "valence": 0.0, "arousal": 0.2,
     "keywords": ["平静", "还好", "没什么", "淡淡的", "随便"]},
    {"code": "boredom", "name": "无聊", "parent": "other", "valence": -0.2, "arousal": 0.2,
     "keywords": ["无聊", "没意思", "闷", "闲着", "打发时间", "发呆", "没劲"]},
    {"code": "embarrassment", "name": "尴尬", "parent": "other", "valence": -0.3, "arousal": 0.6,
     "keywords": ["尴尬", "不好接", "无语", "社死", "卡住"]},
    {"code": "shyness", "name": "害羞", "parent": "other", "valence": 0.2, "arousal": 0.6,
     "keywords": ["害羞", "脸红", "别说了", "不好意思", "讨厌啦"]},
    {"code": "tenderness", "name": "心疼", "parent": "other", "valence": -0.2, "arousal": 0.5,
     "keywords": ["心疼", "不舍得", "别太累", "委屈你", "心疼你"]},
    {"code": "curiosity", "name": "好奇", "parent": "other", "valence": 0.3, "arousal": 0.6,
     "keywords": ["好奇", "想看看", "为什么", "为啥", "什么意思", "有意思", "想知道"]},
    {"code": "nostalgia", "name": "怀念", "parent": "other", "valence": 0.0, "arousal": 0.4,
     "keywords": ["怀念", "以前", "那时候", "还记得", "从前"]},
    {"code": "admiration", "name": "钦佩", "parent": "other", "valence": 0.6, "arousal": 0.4,
     "keywords": ["佩服", "钦佩", "敬佩", "厉害啊", "真行"]},
    {"code": "sympathy", "name": "同情", "parent": "other", "valence": -0.2, "arousal": 0.4,
     "keywords": ["同情", "可怜", "不容易", "太难了", "抱抱你"]},
    {"code": "neutral", "name": "中性", "parent": "other", "valence": 0.0, "arousal": 0.3,
     "keywords": []},
]

EMOTION_BY_CODE = {e["code"]: e for e in EMOTIONS}

# nature → 倾向情绪（交叉校验用）
NATURE_EMOTION_HINT = {
    "praise": ["joy", "affection", "pride"],
    "tease": ["amusement", "affection", "shyness"],
    "blame": ["hurt", "guilt", "disappointment"],
    "scold": ["anger", "hurt", "fear"],
    "joke": ["amusement", "joy"],
    "request": ["calm", "hope"],
    "emotion": ["sadness", "joy", "anxiety", "fatigue"],
}

_EMO_WORDS = re.compile(
    r"难过|伤心|开心|高兴|生气|害怕|焦虑|担心|委屈|失望|孤独|累|困|烦|哭|笑|"
    r"谢谢|对不起|心疼|想你|讨厌|恶心|紧张|慌|兴奋|激动|平静|无聊|尴尬|害羞|好奇"
)
_NEG_WORDS = re.compile(r"不(?:开心|高兴|舒服|安|放心|想)|没(?:意思|劲儿|劲)|别(?:难过|担心)")


def lib_rows() -> list[dict]:
    """给 store 播种用的行。"""
    return [
        {
            "code": e["code"],
            "name": e["name"],
            "parent": e["parent"],
            "valence": float(e["valence"]),
            "arousal": float(e["arousal"]),
            "keywords": list(e["keywords"]),
        }
        for e in EMOTIONS
    ]


def detect_emotion_who(text: str, *, speaker: str = "") -> str:
    """这条记忆的情绪是谁的：me / owner / other（用不到 group）。"""
    t = str(text or "")
    m = re.search(r"(?:我|俺)[^。！？]{0,6}(" + _EMO_WORDS.pattern + r")", t)
    m2 = re.search(rf"(?:你|{names.bot_alt()})[^。！？]{{0,6}}(" + _EMO_WORDS.pattern + r")", t)
    if m2 and not m:
        return "me"
    if m:
        return speaker or "other"
    if re.search(rf"(?:你|{names.bot_alt()})[^。！？]{{0,6}}(?:累|难过|委屈|开心|烦)", t):
        return "me"
    return speaker or "other"


def classify_emotion(
    text: str,
    *,
    nature: str = "",
    valence: float | None = None,
    arousal: float | None = None,
    speaker: str = "",
    target: str = "",
) -> dict:
    """规则判情绪，返回 {emotion, conf, secondary, intensity, who, evidence}。"""
    t = str(text or "").strip()
    if not t:
        return {
            "emotion": "neutral", "conf": 0.5, "secondary": [], "intensity": 0.0,
            "who": speaker or "other", "evidence": "",
        }

    scores: dict[str, float] = {}
    evidence = ""
    for e in EMOTIONS:
        for kw in e["keywords"]:
            if kw and kw in t:
                scores[e["code"]] = scores.get(e["code"], 0.0) + 0.55
                if not evidence:
                    idx = t.find(kw)
                    evidence = t[max(0, idx - 6): idx + len(kw) + 6].strip()[:60]
                break

    keyword_hit = bool(scores)
    # 交叉校验：只有关键词一个都没命中时，才用 nature 倾向给个方向（避免噪声）
    if not scores:
        for code in NATURE_EMOTION_HINT.get(str(nature or ""), []):
            scores[code] = scores.get(code, 0.0) + 0.18

    # 数值交叉：valence 明显为正/负时才给方向分
    if valence is not None:
        try:
            v = float(valence)
            if v >= 0.2:
                for code in ("joy", "contentment", "affection", "relief", "gratitude"):
                    scores[code] = scores.get(code, 0.0) + 0.08
            elif v <= -0.2:
                for code in ("sadness", "hurt", "anger", "anxiety", "disappointment"):
                    scores[code] = scores.get(code, 0.0) + 0.08
        except (TypeError, ValueError):
            pass

    if not scores:
        return {
            "emotion": "neutral", "conf": 0.55, "secondary": [], "intensity": 0.2,
            "who": detect_emotion_who(t, speaker=speaker), "evidence": "",
        }

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top_code, top_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    conf = min(0.95, 0.42 + top_score)
    if top_score - second < 0.10:
        conf = max(0.50, conf - 0.10)
    meta = EMOTION_BY_CODE.get(top_code, {})
    intensity = 0.4 + 0.3 * (1.0 if meta.get("arousal", 0.5) >= 0.6 else 0.0)
    if re.search(r"真的|非常|特别|太|超|最", t):
        intensity += 0.15
    who = detect_emotion_who(t, speaker=speaker)
    # 没命中情绪词、只能靠 nature 推的：情绪归「被说的人」
    if not keyword_hit and target == "me":
        who = "me"
    return {
        "emotion": top_code,
        "conf": round(conf, 2),
        "secondary": [c for c, _ in ranked[1:3]],
        "intensity": round(max(0.0, min(1.0, intensity)), 2),
        "who": who,
        "evidence": evidence,
    }


def emotion_cn(code: str) -> str:
    return str(EMOTION_BY_CODE.get(str(code or ""), {}).get("name") or code or "")


# 强情绪痕迹：感叹、省略、拟声、脏话、撒娇、吐槽腔。
# 用于「这条记忆到底表没表现出情绪」的守卫——只是陈述事情的不算。
# 注意别被假朋友骗：「工服了」不是「服了」，「拒绝了」不是「绝了」。
_EMO_MARK = re.compile(
    r"[！!…～~]|哈哈|嘿嘿|呜呜|啊啊|唉|哎|啧|无语|(?<![工衣西校制旗])服了|"
    r"(?<![拒])绝了|救命|麻了|裂开|"
    r"烦死|好烦|气死|气人|难过|伤心|开心|高兴|害怕|担心|委屈|失望|孤独|"
    r"谢谢|对不起|心疼|想你|讨厌|恶心|紧张|慌|兴奋|激动|无聊|尴尬|害羞|好奇"
)


def has_emotion_evidence(text: str, code: str = "") -> bool:
    """这段文字里有没有情绪痕迹（该情绪的触发词，或明显的情绪标记）。

    只是记录「谁说了什么事实」的，不算有情绪。
    """
    t = str(text or "").strip()
    if not t:
        return False
    kws = (EMOTION_BY_CODE.get(str(code or ""), {}) or {}).get("keywords") or []
    if any(k and k in t for k in kws):
        return True
    return bool(_EMO_MARK.search(t))


__all__ = [
    "has_emotion_evidence",
    "EMOTIONS",
    "EMOTION_BY_CODE",
    "NATURE_EMOTION_HINT",
    "lib_rows",
    "classify_emotion",
    "detect_emotion_who",
    "emotion_cn",
]
