"""知识边界自检：让模型看着证据judge自己到底知不知道。

不做关键词猜测，而是把「检索到的证据」摆到模型面前，让它给一个把握度 p（0~1）
加一句依据和「还缺什么」。三档只是 p 的区间，不再含糊。
"""
from __future__ import annotations

import json
import re

LABEL_KNOW = "知道"
LABEL_MAYBE = "大概"
LABEL_UNKNOWN = "不知道"

# p 的判档阈值
KNOW_AT = 0.75
MAYBE_AT = 0.40

_SYSTEM = (
    "你是{bot_name}，正在做回答前的自检。\n"
    "你要判断的是：**你自己**到底知不知道这个问题的答案。\n"
    "不要讨好提问的人，也不要用「我好像在哪看过」冒充知道。"
)

_PROMPT = (
    "# 别人问你的话\n{question}\n\n"
    "# 你自己有的证据（记忆 / 知识库 / 学过的东西）\n{evidence}\n\n"
    "# 怎么判\n"
    "- 证据直接回答了问题、你也确信是对的 → p 0.80~0.95\n"
    "- 证据只沾边、或你只有个印象、细节记不清 → p 0.40~0.70\n"
    "- 证据里没有、你也没真正学过 → p 0.05~0.35\n"
    "- 别把「听说过这个词」当成知道；别把别人的事当成你亲历的。\n\n"
    "# 输出\n"
    "只输出一个 JSON 对象，不要解释：\n"
    '{{"p": 0.0, "label": "知道|大概|不知道", '
    '"reason": "一句话说清为什么是这个把握", '
    '"missing": "要真弄明白这个问题，还缺什么（不知道时必填）"}}\n'
    "label 必须和 p 对得上：p>=0.75 用「知道」；0.40~0.75 用「大概」；<0.40 用「不知道」。"
)


def build_judge_prompt(
    question: str, evidence: list[dict] | None, *, bot_name: str = "我"
) -> tuple[str, str]:
    """返回 (system, user)。evidence: [{kind, text}]"""
    q = str(question or "").strip()
    lines: list[str] = []
    for e in evidence or []:
        kind = str(e.get("kind") or "").strip()
        text = str(e.get("text") or "").strip()
        if not text:
            continue
        lines.append(f"- [{kind}] {text[:160]}")
    ev = "\n".join(lines) if lines else "（什么都没检索到：记忆里没有，知识库里也没有，也没学过）"
    return (
        _SYSTEM.format(bot_name=str(bot_name or "我")),
        _PROMPT.format(question=q[:300], evidence=ev),
    )


def label_for(p: float) -> str:
    try:
        v = float(p)
    except (TypeError, ValueError):
        v = 0.0
    if v >= KNOW_AT:
        return LABEL_KNOW
    if v >= MAYBE_AT:
        return LABEL_MAYBE
    return LABEL_UNKNOWN


def parse_judge(raw: str) -> dict:
    """解析自检结果；不合法返回 {}。"""
    text = str(raw or "")
    i, j = text.find("{"), text.rfind("}")
    if i < 0 or j <= i:
        return {}
    try:
        obj = json.loads(text[i: j + 1])
    except Exception:
        return {}
    if not isinstance(obj, dict):
        return {}
    try:
        p = float(obj.get("p"))
    except (TypeError, ValueError):
        return {}
    p = max(0.0, min(1.0, p))
    reason = str(obj.get("reason") or "").strip()[:160]
    missing = str(obj.get("missing") or "").strip()[:160]
    label = str(obj.get("label") or "").strip()
    # 以 p 为准，标签只做展示（模型常把标签写飘）
    fixed = label_for(p)
    if label not in (LABEL_KNOW, LABEL_MAYBE, LABEL_UNKNOWN):
        label = fixed
    return {"p": round(p, 2), "label": fixed, "claimed": label, "reason": reason,
            "missing": missing}


_QUESTION_RE = re.compile(
    r"[?？]|吗|呢|什么|为什么|为啥|怎么|如何|是不是|能不能|要不要|多少|哪|谁|"
    r"你知道吗|你知道|懂不懂|知不知道|告诉我.*(?:是|啥)"
)


def looks_like_question(text: str, *, max_len: int = 120) -> bool:
    """值不值得为这句话多花一次自检调用。"""
    t = str(text or "").strip()
    if not t or len(t) > max_len:
        return False
    return bool(_QUESTION_RE.search(t))


__all__ = [
    "build_judge_prompt",
    "parse_judge",
    "label_for",
    "looks_like_question",
    "KNOW_AT",
    "MAYBE_AT",
    "LABEL_KNOW",
    "LABEL_MAYBE",
    "LABEL_UNKNOWN",
]
