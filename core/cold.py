"""冷活化因子（重新设计）：什么样的记忆值得在空闲时自己冒出来。

旧版只用 importance × 概率 × 日期临近，导致「重要但无聊的事」和
「真正揪着心的事」抢同一份概率。新版把「值得回想」拆成六个可解释的维度：

  level       分量：等级 0~5 为主，importance 只当先验
  unresolved  没完的事：followup / 承诺 / 嘱托 / 提问 / 惦记关键词
  emotion     温度：非中性情绪，情绪强度 + |valence|
  owner       跟她/主人有关：with_owner、who_id、layer 里的人
  evidence    可信度：亲历 > 查到 > 听说 > 旁听 > 推测 > 想象
  detail      具体可聊：有数字/时间/细节，长度适中

最终 worth 0~1，再换成概率倍率（worth=0.5 时倍率 1.0，越高越陡）。
情绪冲突类（真骂 / 批评 / 强烈负面）在冷活化里额外压低——主动想起
吵架旧账一般不会让人舒服。
"""
from __future__ import annotations

import math
import re

DEFAULT_WEIGHTS = (
    "level=0.34,unresolved=0.20,emotion=0.16,"
    "owner=0.16,evidence=0.08,detail=0.06"
)

EVIDENCE_SCORE = {
    "亲历": 1.0,
    "查到": 0.9,
    "听说": 0.65,
    "转述": 0.55,
    "旁听": 0.5,
    "推测": 0.3,
    "想象": 0.15,
}

_OPEN_RE = re.compile(
    r"(答应|承诺|说好|保证|一定|我会|还在|没做完|没出结果|没跑通|没补|"
    r"准备|打算|下次|回头|改天|过几天|生日|考试|面试|出差|旅行|机票|火车|"
    r"结婚|纪念日|放假|开学|医院|住院|生病|发烧|身体|不舒服|体检|吃药|手术|"
    r"受伤|难过|委屈|吵架|生气|伤心|哭|崩溃|失眠|焦虑|压力)"
)
_SPECIFIC_RE = re.compile(r"(\d|今天|明天|昨天|后天|下周|上周|这个月|下个月|号|点|岁|分钟|小时)")


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _num(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def level_score(row: dict) -> float:
    """分量：level 为主，importance 当先验。"""
    imp = _clamp(_num(row.get("importance"), 0.5))
    lv = int(_num(row.get("level"), 0))
    if lv > 0:
        return _clamp(0.75 * (lv / 5.0) + 0.25 * imp)
    return imp


def unresolved_score(row: dict) -> float:
    """没完的事 / 惦记的事。"""
    out = 0.0
    if int(_num(row.get("followup"), 0)) > 0:
        out = 1.0
    nature = str(row.get("nature") or "")
    if nature in ("promise", "request", "question"):
        out = max(out, 0.8)
    note = str(row.get("note") or "")
    if note in ("答应的事", "未完成", "身体/健康", "重要日期", "关系"):
        out = max(out, 0.8)
    if _OPEN_RE.search(str(row.get("content") or "")):
        out = max(out, 1.0)
    return out


def emotion_score(row: dict) -> float:
    """情绪温度：非中性才计。"""
    emo = str(row.get("emotion") or "")
    if not emo or emo == "neutral":
        return 0.0
    v = _clamp(abs(_num(row.get("valence"), 0.0)))
    a = _clamp(_num(row.get("arousal"), 0.3))
    return _clamp(0.45 + 0.30 * v + 0.35 * a)


def owner_score(row: dict, owner_id: str = "") -> float:
    """跟她/主人有关。"""
    if int(_num(row.get("with_owner"), 0)) > 0:
        return 1.0
    if owner_id and str(row.get("who_id") or "") == str(owner_id):
        return 0.9
    layer = str(row.get("layer") or "").lower()
    if "owner" in layer:
        return 0.85
    return 0.0


def evidence_score(row: dict) -> float:
    ev = str(row.get("evidence") or "").strip()
    if not ev:
        return 0.5
    return EVIDENCE_SCORE.get(ev, 0.5)


def detail_score(row: dict) -> float:
    text = str(row.get("content") or "")
    specific = 1.0 if _SPECIFIC_RE.search(text) else 0.4
    length = 1.0 if 10 <= len(text) <= 180 else 0.5
    return 0.5 * specific + 0.5 * length


COMPONENTS = {
    "level": level_score,
    "unresolved": unresolved_score,
    "emotion": emotion_score,
    "owner": owner_score,
    "evidence": evidence_score,
    "detail": detail_score,
}


def parse_weights(spec: str = "") -> dict[str, float]:
    out = {k: 0.0 for k in COMPONENTS}
    text = str(spec or "").strip()
    if not text:
        text = DEFAULT_WEIGHTS
    for part in text.split(","):
        k, sep, v = part.partition("=")
        if not sep:
            continue
        key = k.strip().lower()
        if key not in out:
            continue
        try:
            out[key] = max(0.0, float(v.strip()))
        except (TypeError, ValueError):
            continue
    if sum(out.values()) <= 0:
        for part in DEFAULT_WEIGHTS.split(","):
            k, sep, v = part.partition("=")
            if sep:
                out[k.strip()] = float(v)
    return out


def conflict_factor(row: dict, *, penalty: float = 0.4) -> float:
    """冷活化的「别翻旧账」：真骂/批评/强负面情绪压低。"""
    nature = str(row.get("nature") or "")
    if nature in ("scold", "blame"):
        return max(0.0, min(1.0, float(penalty)))
    v = _num(row.get("valence"), 0.0)
    a = _num(row.get("arousal"), 0.0)
    if v <= -0.4 and a >= 0.6:
        return max(0.0, min(1.0, float(penalty) + 0.2))
    return 1.0


def worth(
    row: dict,
    *,
    owner_id: str = "",
    weights: str = "",
    conflict_penalty: float = 0.4,
) -> dict:
    """算这条记忆「值不值得在空闲时想起」。

    返回 {"worth": 0~1, "parts": {维度: 0~1}, "weights": {维度: 权重},
          "conflict": 倍率}
    worth 已乘过冲突倍率（0.4~1.0）。
    """
    ws = parse_weights(weights)
    parts: dict[str, float] = {}
    for key in COMPONENTS:
        if key == "owner":
            parts[key] = owner_score(row, owner_id)
        else:
            parts[key] = _clamp(COMPONENTS[key](row))
    total = sum(ws.get(k, 0.0) * parts[k] for k in COMPONENTS)
    cf = conflict_factor(row, penalty=conflict_penalty)
    return {
        "worth": _clamp(total * cf),
        "parts": parts,
        "weights": ws,
        "conflict": cf,
    }


def cold_factor(worth_value: float, *, k: float = 2.8) -> float:
    """worth 0~1 → 概率倍率；0.5 是基准 1.0，越高越陡。"""
    return round(math.exp(float(k) * (_clamp(worth_value) - 0.5)), 3)


def describe(info: dict, content: str = "") -> str:
    """日志用：一句话说明为什么想起它。"""
    parts = info.get("parts") or {}
    ws = info.get("weights") or {}
    ranked = sorted(
        ((k, ws.get(k, 0.0) * parts.get(k, 0.0)) for k in parts),
        key=lambda x: x[1],
        reverse=True,
    )
    top = "、".join(f"{k}:{v:.2f}" for k, v in ranked[:3] if v > 0)
    return f"worth={info.get('worth', 0):.2f}（{top or '无'}） {str(content or '')[:25]}"


__all__ = [
    "DEFAULT_WEIGHTS",
    "COMPONENTS",
    "EVIDENCE_SCORE",
    "parse_weights",
    "level_score",
    "unresolved_score",
    "emotion_score",
    "owner_score",
    "evidence_score",
    "detail_score",
    "conflict_factor",
    "worth",
    "cold_factor",
    "describe",
]
