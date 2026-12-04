"""面板后端 API。

页面在 views/dashboard/，通过 AstrBot 的 plugin view 机制加载，
调这里的接口拿数据。路由前缀 /Humanlike_Memory/page。

三个接口：
  GET  stats   统计（总数、各状态、各类型、各性质）
  GET  atoms   列表（支持状态/类型/关键词筛选 + 分页）
  GET  atom    单条详情
"""
from __future__ import annotations

import json
import time
from typing import Any

from astrbot.api import logger
from astrbot.api.web import json_response, request

from .emotion import emotion_cn
from .injector import human_age as _human_age_core
from .levels import level_cn as _level_cn

def _fmt_ts(ts: Any) -> str:
    try:
        t = float(ts or 0)
    except (TypeError, ValueError):
        return "-"
    if t <= 0:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


PLUGIN_NAME = "Humanlike_Memory"
PAGE_API_PREFIX = f"/{PLUGIN_NAME}/page"

STATUS_CN = {
    "candidate": "暂存",
    "active": "正式",
    "dormant": "待定",
    "archived": "遗忘库",
    "expired": "过期",
    "forgotten": "已遗忘",
    "dropped": "已丢弃",
}

TYPE_CN = {
    "command": "命令",
    "promise": "承诺",
    "praise": "夸奖",
    "blame": "批评",
    "fact": "事实",
    "emotion": "情绪",
    "request": "提问",
    "smalltalk": "闲聊",
}

LAYER_CN = {
    "owner_to_me": "主人→她",
    "owner_to_other": "主人→别人",
    "me_to_owner": "她→主人",
    "me_to_other": "她→别人",
    "other_to_me": "别人→她",
    "other_to_other": "别人之间",
}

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

SUBTYPE_CN = {
    "rule": "规矩",
    "action": "一次性任务",
    "teaching": "教导",
    "person": "人物",
    "event": "事件",
    "observe": "旁观",
    "trait": "属性",
    "relation": "关系",
    "state": "状态",
    "knowledge": "知识",
    "behavior": "行为批评",
    "identity": "人格否定",
}


def _human_age(ts: float) -> str:
    if not ts:
        return "未知"
    return _human_age_core(float(ts))


def _atom_row(atom) -> dict[str, Any]:
    """原子 → 前端要的扁平结构。"""
    return {
        "id": atom.atom_id,
        "content": atom.content,
        "status": atom.status,
        "status_cn": STATUS_CN.get(atom.status, atom.status),
        "layer": atom.layer,
        "layer_cn": LAYER_CN.get(atom.layer, atom.layer),
        "type": atom.mtype,
        "type_cn": TYPE_CN.get(atom.mtype, atom.mtype),
        "subtype": atom.subtype,
        "subtype_cn": SUBTYPE_CN.get(atom.subtype, atom.subtype),
        "nature": atom.nature,
        "nature_cn": NATURE_CN.get(atom.nature, atom.nature),
        "nature_conf": round(float(atom.nature_conf or 0), 2),
        "nature_meta": getattr(atom, "nature_meta", {}) or {},
        "emotion": getattr(atom, "emotion", "") or "",
        "emotion_cn": emotion_cn(getattr(atom, "emotion", "") or ""),
        "emotion_conf": round(float(getattr(atom, "emotion_conf", 0) or 0), 2),
        "emotion_meta": getattr(atom, "emotion_meta", {}) or {},
        "privacy": atom.privacy,
        "who_id": atom.who_id,
        "who_name": atom.who_name,
        "source": atom.source,
        "with_owner": bool(atom.with_owner),
        "importance": round(float(atom.importance or 0), 2),
        "create_time": atom.create_time,
        "create_text": (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(atom.create_time))
            if atom.create_time
            else "未知"
        ),
        "age": _human_age(atom.create_time),
        "ttl_days": round(float(atom.ttl_days or 0), 1),
        "expires_text": (
            time.strftime("%Y-%m-%d", time.localtime(atom.expires_at))
            if atom.expires_at
            else "-"
        ),
        "partition_key": atom.partition_key,
        "topic": atom.topic,
        "reinforce": int(atom.reinforce_count or 0),
        "memory_id": atom.memory_id,
        "level": int(getattr(atom, "level", 0) or 0),
        "level_cn": _level_cn(int(getattr(atom, "level", 0) or 0)),
        "level_reason": str(getattr(atom, "level_reason", "") or ""),
        "level_by": str(getattr(atom, "level_by", "") or ""),
        "superseded_by": int(getattr(atom, "superseded_by", 0) or 0),
        "superseded_at": float(getattr(atom, "superseded_at", 0) or 0),
        "last_injected_at": float(getattr(atom, "last_injected_at", 0) or 0),
    }


class PageApi:
    def __init__(self, plugin) -> None:
        self.plugin = plugin

    def register_routes(self) -> None:
        register = self.plugin.context.register_web_api
        register(f"{PAGE_API_PREFIX}/stats", self.get_stats, ["GET"], "HLM stats")
        register(f"{PAGE_API_PREFIX}/atoms", self.list_atoms, ["GET"], "HLM atoms")
        register(f"{PAGE_API_PREFIX}/atom", self.get_atom, ["GET"], "HLM atom detail")
        register(f"{PAGE_API_PREFIX}/atom/update", self.update_atom, ["POST"], "HLM atom update")
        register(f"{PAGE_API_PREFIX}/atom/delete", self.delete_atom, ["POST"], "HLM atom delete")
        register(f"{PAGE_API_PREFIX}/emotions", self.list_emotions, ["GET"], "HLM emotions")
        register(f"{PAGE_API_PREFIX}/export", self.export_atoms, ["GET"], "HLM export")
        register(f"{PAGE_API_PREFIX}/atom/reclassify", self.reclassify_atom, ["POST"], "HLM reclassify")
        register(f"{PAGE_API_PREFIX}/atom/restore", self.restore_atom, ["POST"], "HLM atom restore")
        register(f"{PAGE_API_PREFIX}/atom/batch", self.batch_atoms, ["POST"], "HLM atom batch")
        register(f"{PAGE_API_PREFIX}/todos", self.get_todos, ["GET"], "HLM todos")
        register(f"{PAGE_API_PREFIX}/people", self.list_people, ["GET"], "HLM people")
        register(f"{PAGE_API_PREFIX}/person", self.get_person, ["GET"], "HLM person detail")
        register(f"{PAGE_API_PREFIX}/relations", self.list_relations, ["GET"], "HLM relations")
        register(f"{PAGE_API_PREFIX}/graph", self.get_graph, ["GET"], "HLM relation graph")
        register(f"{PAGE_API_PREFIX}/quality", self.get_quality, ["GET"], "HLM data quality")
        register(f"{PAGE_API_PREFIX}/config", self.get_config, ["GET"], "HLM config")
        register(f"{PAGE_API_PREFIX}/config", self.save_config, ["POST"], "HLM config save")
        register(f"{PAGE_API_PREFIX}/activations", self.list_activations, ["GET"], "HLM activations")
        register(f"{PAGE_API_PREFIX}/activation", self.set_activation, ["POST"], "HLM activation")
        # 人物卡：称呼 / 身份 / 习惯
        register(f"{PAGE_API_PREFIX}/persons", self.list_persons, ["GET"], "HLM person cards")
        register(f"{PAGE_API_PREFIX}/person/update", self.update_person, ["POST"], "HLM person upsert")
        register(f"{PAGE_API_PREFIX}/person/alias", self.person_alias, ["POST"], "HLM person alias")
        register(f"{PAGE_API_PREFIX}/person/delete", self.delete_person, ["POST"], "HLM person delete")
        # 知识库
        register(f"{PAGE_API_PREFIX}/knowledge", self.list_knowledge, ["GET"], "HLM knowledge")
        register(f"{PAGE_API_PREFIX}/knowledge/delete", self.delete_knowledge, ["POST"], "HLM knowledge delete")
        # 我不知道
        register(f"{PAGE_API_PREFIX}/unknowns", self.list_unknowns, ["GET"], "HLM unknowns")
        register(f"{PAGE_API_PREFIX}/unknown/resolve", self.resolve_unknown, ["POST"], "HLM unknown resolve")
        register(f"{PAGE_API_PREFIX}/unknown/delete", self.delete_unknown, ["POST"], "HLM unknown delete")

    # ---------- 接口 ----------

    async def get_stats(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            async with store._connect() as db:
                cur = await db.execute("SELECT status, COUNT(*) FROM atoms GROUP BY status")
                by_status = {str(r[0]): int(r[1]) for r in await cur.fetchall()}

                cur = await db.execute("SELECT mtype, COUNT(*) FROM atoms GROUP BY mtype")
                by_type = {str(r[0]): int(r[1]) for r in await cur.fetchall()}

                cur = await db.execute(
                    "SELECT COALESCE(NULLIF(nature,''),'(未定性)'), COUNT(*) FROM atoms GROUP BY 1"
                )
                by_nature = {str(r[0]): int(r[1]) for r in await cur.fetchall()}

                cur = await db.execute(
                    "SELECT COALESCE(NULLIF(emotion,''),'(未分类)'), COUNT(*) FROM atoms GROUP BY 1"
                )
                by_emotion_raw = {str(r[0]): int(r[1]) for r in await cur.fetchall()}
                by_emotion = {
                    (emotion_cn(k) or k): v for k, v in by_emotion_raw.items()
                }

                cur = await db.execute("SELECT COUNT(*) FROM memories")
                mem_n = int((await cur.fetchone())[0])

                cur = await db.execute(
                    "SELECT importance FROM atoms WHERE status IN ('active','candidate')"
                )
                imps = [float(r[0] or 0) for r in await cur.fetchall()]
            avg_imp = round(sum(imps) / len(imps), 2) if imps else 0.0
            total = sum(by_status.values())
            return json_response(
                {
                    "status": "ok",
                    "data": {
                        "memories": mem_n,
                        "atoms_total": total,
                        "by_status": by_status,
                        "by_status_cn": {
                            STATUS_CN.get(k, k): v for k, v in by_status.items()
                        },
                        "by_type": by_type,
                        "by_type_cn": {TYPE_CN.get(k, k): v for k, v in by_type.items()},
                        "by_nature": by_nature,
                        "by_emotion": by_emotion,
                        "by_emotion_raw": by_emotion_raw,
                        "avg_importance": avg_imp,
                        "semantic": bool(getattr(store, "vector_index", None)),
                    },
                }
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板统计失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def list_atoms(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        q = request.query
        status = str(q.get("status") or "").strip()
        mtype = str(q.get("type") or "").strip()
        nature = str(q.get("nature") or "").strip()
        keyword = str(q.get("q") or "").strip()
        try:
            page = max(1, int(q.get("page") or 1))
            size = min(200, max(1, int(q.get("size") or 30)))
        except (TypeError, ValueError):
            page, size = 1, 30

        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status = ?")
            params.append(status)
        if mtype:
            where.append("mtype = ?")
            params.append(mtype)
        if nature:
            where.append("nature = ?")
            params.append(nature)
        emotion = str(q.get("emotion") or "").strip()
        if emotion:
            where.append("emotion = ?")
            params.append(emotion)
        low = str(q.get("low") or "").strip()
        if low in ("1", "true", "yes"):
            where.append(
                "(COALESCE(nature_conf,0) < 0.7 OR COALESCE(emotion_conf,0) < 0.7)"
            )
        if keyword:
            where.append("content LIKE ?")
            params.append(f"%{keyword}%")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        offset = (page - 1) * size
        order = str(q.get("order") or "time").strip().lower()
        order_sql = {
            "time": "create_time DESC",
            "importance": "importance DESC, create_time DESC",
            "access": "last_access DESC, create_time DESC",
            "old": "create_time ASC",
        }.get(order, "create_time DESC")

        try:
            async with store._connect() as db:
                cur = await db.execute(f"SELECT COUNT(*) FROM atoms {clause}", params)
                total = int((await cur.fetchone())[0])
                cur = await db.execute(
                    f"SELECT * FROM atoms {clause} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                    [*params, size, offset],
                )
                rows = await cur.fetchall()
            atoms = [store._row_to_atom(r) for r in rows]
            return json_response(
                {
                    "status": "ok",
                    "data": {
                        "items": [_atom_row(a) for a in atoms],
                        "total": total,
                        "page": page,
                        "size": size,
                        "pages": max(1, (total + size - 1) // size),
                    },
                }
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板列表失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def export_atoms(self):
        """按当前筛选导出记忆：json / csv / markdown。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        q = request.query
        status = str(q.get("status") or "").strip()
        mtype = str(q.get("type") or "").strip()
        nature = str(q.get("nature") or "").strip()
        emotion = str(q.get("emotion") or "").strip()
        keyword = str(q.get("q") or "").strip()
        fmt = str(q.get("format") or "json").strip().lower()
        ids_raw = str(q.get("ids") or "").strip()
        try:
            offset = max(0, int(q.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = min(5000, max(1, int(q.get("limit") or 2000)))
        except (TypeError, ValueError):
            limit = 2000

        where: list[str] = []
        params: list[Any] = []
        if ids_raw:
            ids = []
            for part in ids_raw.split(","):
                try:
                    ids.append(int(part.strip()))
                except (TypeError, ValueError):
                    continue
            if not ids:
                return json_response(
                    {"status": "error", "message": "没有有效的 id"}, status_code=400
                )
            where.append(f"id IN ({','.join('?' * len(ids))})")
            params.extend(ids)
        if status:
            where.append("status = ?")
            params.append(status)
        if mtype:
            where.append("mtype = ?")
            params.append(mtype)
        if nature:
            where.append("nature = ?")
            params.append(nature)
        if emotion:
            where.append("emotion = ?")
            params.append(emotion)
        if keyword:
            where.append("content LIKE ?")
            params.append(f"%{keyword}%")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        try:
            async with store._connect() as db:
                cur = await db.execute(
                    f"SELECT * FROM atoms {clause} ORDER BY create_time DESC LIMIT ? OFFSET ?",
                    [*params, limit, offset],
                )
                rows = await cur.fetchall()
            atoms = [store._row_to_atom(r) for r in rows]
            items = [_atom_row(a) for a in atoms]
            stamp = time.strftime("%Y%m%d_%H%M")
            if fmt == "csv":
                import csv
                import io

                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(
                    ["id", "内容", "状态", "类型", "子类型", "谁对谁", "性质",
                     "情绪", "情绪归属", "说话人", "重要性", "时间", "会话"]
                )
                for a in items:
                    w.writerow(
                        [
                            a["id"], a["content"], a["status_cn"], a["type_cn"],
                            a.get("subtype_cn") or "", a["layer_cn"], a["nature_cn"],
                            a.get("emotion_cn") or "",
                            (a.get("emotion_meta") or {}).get("who") or "",
                            a.get("who_name") or "", a["importance"],
                            a["create_text"], a.get("partition_key") or "",
                        ]
                    )
                content = buf.getvalue()
                filename = f"记忆导出_{stamp}.csv"
            elif fmt in ("md", "markdown"):
                lines = [
                    f"# 记忆导出（{len(items)} 条）",
                    "",
                    f"> 导出于 {time.strftime('%Y-%m-%d %H:%M')}",
                    "",
                ]
                for a in items:
                    emo = a.get("emotion_cn") or ""
                    who = (a.get("emotion_meta") or {}).get("who") or ""
                    tags = " · ".join(
                        x for x in (
                            a["nature_cn"], (emo + ("/" + who if who else "")) if emo else "",
                            a["layer_cn"], f"重要性 {a['importance']}",
                        ) if x
                    )
                    lines.append(f"- **#{a['id']}** {a['content']}")
                    lines.append(f"  - {tags} · {a['create_text']}")
                content = "\n".join(lines)
                filename = f"记忆导出_{stamp}.md"
            else:
                content = json.dumps(
                    {"exported_at": time.strftime("%Y-%m-%d %H:%M"), "count": len(items), "items": items},
                    ensure_ascii=False,
                    indent=2,
                )
                filename = f"记忆导出_{stamp}.json"
            return json_response(
                {
                    "status": "ok",
                    "data": {"content": content, "filename": filename, "count": len(items)},
                }
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 导出失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def get_atom(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            atom_id = int(request.query.get("id") or 0)
        except (TypeError, ValueError):
            atom_id = 0
        if not atom_id:
            return json_response({"status": "error", "message": "缺少 id"}, status_code=400)
        atom = await store.get_atom(atom_id)
        if atom is None:
            return json_response({"status": "error", "message": "没找到这条记忆"}, status_code=404)
        data = _atom_row(atom)
        data["context"] = atom.context if isinstance(atom.context, list) else []
        data["metadata"] = atom.metadata if isinstance(atom.metadata, dict) else {}
        # 定性时归纳的：谁、什么时候、什么事、人物关系
        if isinstance(atom.nature_meta, dict):
            data["digest"] = atom.nature_meta.get("digest") or {}
        # 「这条记忆为什么存在」：来源会话 + 那次总结的摘要
        try:
            async with store._connect() as db:
                cur = await db.execute(
                    "SELECT summary, topics, participants, session_id, create_time, is_group "
                    "FROM memories WHERE id = ?",
                    (int(atom.memory_id or 0),),
                )
                m = await cur.fetchone()
            if m is not None:
                data["memory_summary"] = str(m["summary"] or "")
                data["memory_topics"] = str(m["topics"] or "[]")
                data["memory_participants"] = str(m["participants"] or "[]")
                data["session_id"] = str(m["session_id"] or "")
                data["memory_is_group"] = bool(m["is_group"] or 0)
                data["memory_time"] = (
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(float(m["create_time"] or 0)))
                    if m["create_time"]
                    else ""
                )
        except Exception:
            pass
        return json_response({"status": "ok", "data": data})

    async def reclassify_atom(self):
        """单条重判：只让模型重判这一条（性质 + 情绪）。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            aid = int(body.get("atom_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if not aid:
            return json_response({"status": "error", "message": "缺少 atom_id"}, status_code=400)
        atom = await store.get_atom(aid)
        if atom is None:
            return json_response({"status": "error", "message": "没找到这条记忆"}, status_code=404)
        try:
            provider = self.plugin.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return json_response({"status": "error", "message": "没有可用的模型"}, status_code=503)

        nature_list = (
            "fact 陈述 / question 提问 / request 嘱托 / promise 承诺 / praise 夸奖 / "
            "tease 调侃（善意地损） / blame 批评（指出问题） / scold 真骂（脏字攻击） / "
            "emotion 情绪 / joke 玩笑"
        )
        emotion_list = (
            "joy 快乐 / excitement 兴奋 / contentment 满足 / affection 温暖 / amusement 好笑 / "
            "pride 得意 / relief 安心 / gratitude 感激 / hope 期待 / sadness 悲伤 / "
            "loneliness 孤独 / disappointment 失落 / hurt 委屈 / guilt 愧疚 / shame 羞耻 / "
            "regret 后悔 / missing 想念 / anger 愤怒 / annoyance 烦躁 / resentment 怨气 / "
            "jealousy 嫉妒 / contempt 不屑 / fear 恐惧 / anxiety 焦虑 / worry 担心 / "
            "insecurity 不安 / surprise 惊讶 / confusion 困惑 / disgust 厌恶 / fatigue 疲惫 / "
            "calm 平静 / boredom 无聊 / embarrassment 尴尬 / shyness 害羞 / tenderness 心疼 / "
            "curiosity 好奇 / nostalgia 怀念 / admiration 钦佩 / sympathy 同情 / neutral 中性"
        )
        prompt = (
            "给下面这条记忆判「性质」和「情绪」，只输出一个 JSON 对象，不要解释。\n"
            f"nature 只能取：{nature_list}。\n"
            f"emotion 只能取：{emotion_list}。\n"
            "emotion_who 是谁的情绪：me（她自己）/ owner（主人）/ other（别人）。\n"
            "intensity 强度 0-1。\n"
            '格式：{"nature":"tease","emotion":"hurt","emotion_who":"me","intensity":0.4}\n\n'
            f"记忆：{str(atom.content or '')[:300]}"
        )
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[])
            raw = str(getattr(resp, "completion_text", "") or "")
            i, j = raw.find("{"), raw.rfind("}")
            obj = json.loads(raw[i : j + 1]) if i >= 0 and j > i else {}
            nature = str(obj.get("nature") or "").strip()
            emotion = str(obj.get("emotion") or "").strip()
            who = str(obj.get("emotion_who") or "").strip() or "other"
            try:
                intensity = float(obj.get("intensity") or 0.4)
            except (TypeError, ValueError):
                intensity = 0.4
            if nature:
                await store.update_nature(aid, nature, reason="面板单条重判", changed_by="owner")
            if emotion:
                await store.set_emotion(
                    aid, emotion, 0.8,
                    {"who": who, "intensity": max(0.0, min(1.0, intensity)), "by": "llm"},
                )
            fresh = await store.get_atom(aid)
            return json_response(
                {"status": "ok", "data": _atom_row(fresh) if fresh else {}, "message": "已重判"}
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 单条重判失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def restore_atom(self):
        """撤销删除 / 从遗忘库捞回来。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            aid = int(body.get("atom_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        status = str(body.get("status") or "active").strip()
        if status not in ("active", "candidate", "dormant", "archived"):
            status = "active"
        if not aid:
            return json_response({"status": "error", "message": "缺少 atom_id"}, status_code=400)
        try:
            ok = await store.update_atom_fields(aid, status=status)
            return json_response(
                {"status": "ok" if ok else "error", "message": "" if ok else "没找到这条记忆"}
            )
        except Exception as e:
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def batch_atoms(self):
        """批量：改状态 / 软删 / 恢复。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        ids = body.get("ids") or []
        action = str(body.get("action") or "status").strip()
        status = str(body.get("status") or "active").strip()
        if status not in ("active", "candidate", "dormant", "archived"):
            status = "active"
        if not isinstance(ids, list) or not ids:
            return json_response({"status": "error", "message": "没有选中记忆"}, status_code=400)
        done = 0
        try:
            for raw in ids[:500]:
                try:
                    aid = int(raw)
                except (TypeError, ValueError):
                    continue
                if action == "delete":
                    ok = await store.update_atom_fields(aid, status="archived")
                elif action == "restore":
                    ok = await store.update_atom_fields(aid, status="active")
                elif action == "hard_delete":
                    ok = await store.delete_atom(aid)
                else:
                    ok = await store.update_atom_fields(aid, status=status)
                if ok:
                    done += 1
            return json_response({"status": "ok", "data": {"done": done}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 批量操作失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def get_todos(self):
        """面板顶部的待办数字。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        out = {"calibrate": 0, "ask_owner": 0, "activations": 0, "dormant": 0, "archived": 0}
        try:
            async with store._connect() as db:
                async def one(sql: str, params=()) -> int:
                    cur = await db.execute(sql, params)
                    row = await cur.fetchone()
                    return int((row or [0])[0] or 0)

                out["calibrate"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE status IN ('active','candidate') "
                    "AND (COALESCE(nature_conf,0) < 0.7 OR COALESCE(emotion_conf,0) < 0.7)"
                )
                out["ask_owner"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE "
                    "json_extract(metadata, '$.ask_owner') = 1 "
                    "AND COALESCE(json_extract(metadata, '$.asked_owner'), 0) = 0"
                )
                out["dormant"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE status = 'dormant'"
                )
                out["archived"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE status = 'archived'"
                )
                out["activations"] = await one(
                    "SELECT COUNT(*) FROM activations WHERE enabled = 1"
                )
            return json_response({"status": "ok", "data": out})
        except Exception as e:
            logger.warning(f"[human_like_mem] 待办统计失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)


    async def update_atom(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            aid = int(body.get("atom_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if not aid:
            return json_response({"status": "error", "message": "缺少 atom_id"}, status_code=400)
        try:
            ok = await store.update_atom_fields(
                aid,
                content=body.get("content"),
                importance=body.get("importance"),
                who_name=body.get("who_name"),
                status=body.get("status"),
            )
            # 分级：面板上手动定档（level_by=owner，之后规则不再覆盖）
            lv = body.get("level")
            if lv is not None and str(lv).strip() != "":
                try:
                    level_ok = await store.set_level(
                        aid, int(lv), by="owner", reason=str(body.get("level_reason") or "面板手改")
                    )
                    ok = bool(ok) or bool(level_ok)
                except (TypeError, ValueError):
                    pass
            return json_response(
                {"status": "ok" if ok else "error", "message": "" if ok else "没有可改的字段"}
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 改记忆失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def delete_atom(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            aid = int(body.get("atom_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if not aid:
            return json_response({"status": "error", "message": "缺少 atom_id"}, status_code=400)
        try:
            soft = bool(body.get("soft", True))
            if soft:
                atom = await store.get_atom(aid)
                if atom is None:
                    return json_response(
                        {"status": "error", "message": "没找到这条记忆"}, status_code=404
                    )
                prev = str(atom.status or "active")
                ok = await store.update_atom_fields(aid, status="archived")
                return json_response(
                    {
                        "status": "ok" if ok else "error",
                        "message": "",
                        "data": {"soft": True, "prev_status": prev},
                    }
                )
            ok = await store.delete_atom(aid)
            return json_response(
                {
                    "status": "ok" if ok else "error",
                    "message": "" if ok else "没找到这条记忆",
                    "data": {"soft": False},
                }
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 删记忆失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    # ---------- 人物 ----------

    async def list_people(self):
        people = getattr(self.plugin, "people", None)
        if people is None:
            return json_response({"status": "error", "message": "人库没准备好"}, status_code=503)
        q = request.query
        status = str(q.get("status") or "").strip()
        keyword = str(q.get("q") or "").strip()
        try:
            page = max(1, int(q.get("page") or 1))
            size = min(200, max(1, int(q.get("size") or 40)))
        except (TypeError, ValueError):
            page, size = 1, 40

        where, params = [], []
        if status:
            where.append("p.status = ?")
            params.append(status)
        if keyword:
            where.append("p.person_id IN (SELECT person_id FROM person_tags WHERE value LIKE ?)")
            params.append(f"%{keyword}%")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        offset = (page - 1) * size

        try:
            async with people._connect() as db:
                cur = await db.execute(f"SELECT COUNT(*) FROM people p {clause}", params)
                total = int((await cur.fetchone())[0])
                cur = await db.execute(
                    f"""SELECT p.*,
                        (SELECT GROUP_CONCAT(value, ' | ') FROM (
                            SELECT value FROM person_tags t WHERE t.person_id = p.person_id
                            ORDER BY CASE kind WHEN 'qq' THEN 0 WHEN 'real_name' THEN 1 ELSE 2 END
                            LIMIT 3)) AS names,
                        (SELECT COUNT(*) FROM relations r WHERE r.to_ts IS NULL
                            AND (r.a_id = p.person_id OR r.b_id = p.person_id)) AS rel_count
                        FROM people p {clause}
                        ORDER BY COALESCE(p.last_seen, p.created_at) DESC LIMIT ? OFFSET ?""",
                    [*params, size, offset],
                )
                rows = await cur.fetchall()
            items = []
            for r in rows:
                d = dict(r)
                # 「我」对这个人的底色
                tone = ""
                try:
                    from .people import ME_ID

                    tone = await people.tone_of(ME_ID, d["person_id"])
                except Exception:
                    pass
                items.append({
                    "person_id": d["person_id"],
                    "tone": tone,
                    "names": d.get("names") or "(无名)",
                    "note": d.get("note") or "",
                    "is_unknown": bool(d.get("is_unknown") or 0),
                    "status": d.get("status") or "active",
                    "mention_count": int(d.get("mention_count") or 0),
                    "importance": round(float(d.get("importance") or 0), 2),
                    "last_seen": d.get("last_seen") or d.get("created_at") or 0,
                    "last_seen_text": (
                        time.strftime("%Y-%m-%d", time.localtime(d["last_seen"]))
                        if d.get("last_seen") else "-"
                    ),
                    "rel_count": int(d.get("rel_count") or 0),
                })
            return json_response({"status": "ok", "data": {
                "items": items, "total": total, "page": page, "size": size,
                "pages": max(1, (total + size - 1) // size)}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板人物失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def get_person(self):
        people = getattr(self.plugin, "people", None)
        if people is None:
            return json_response({"status": "error", "message": "人库没准备好"}, status_code=503)
        pid = str(request.query.get("id") or "").strip()
        if not pid:
            return json_response({"status": "error", "message": "缺少 id"}, status_code=400)
        try:
            card = await people.describe(pid)
            # 「我」对这个人是什么感受
            try:
                from .people import ME_ID

                card["tone"] = await people.tone_of(ME_ID, pid)
            except Exception:
                card["tone"] = ""
            # 关系对方的名字
            for r in card.get("relations") or []:
                other = r["b_id"] if r["a_id"] == pid else r["a_id"]
                oc = await people.describe(other)
                names = [t["value"] for t in oc.get("tags") or [] if t.get("kind") != "qq"]
                r["other_id"] = other
                r["other_name"] = names[0] if names else other
                score = float(r.get("confidence") or 0)
                r["verified"] = (
                    "多方印证" if score >= 0.9
                    else ("只有一方说过" if score >= 0.5 else "我猜的")
                )
            return json_response({"status": "ok", "data": card})
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板单人失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    # ---------- 关系 ----------

    async def list_relations(self):
        people = getattr(self.plugin, "people", None)
        if people is None:
            return json_response({"status": "error", "message": "人库没准备好"}, status_code=503)
        try:
            limit = min(500, max(1, int(request.query.get("limit") or 200)))
        except (TypeError, ValueError):
            limit = 200
        try:
            async with people._connect() as db:
                cur = await db.execute(
                    "SELECT * FROM relations WHERE to_ts IS NULL "
                    "ORDER BY confidence DESC, updated_at DESC LIMIT ?",
                    (limit,),
                )
                rows = [dict(r) for r in await cur.fetchall()]
                # 名字映射
                cur = await db.execute("SELECT person_id, kind, value FROM person_tags")
                name_map = {}
                for t in await cur.fetchall():
                    pid, kind, val = t["person_id"], t["kind"], t["value"]
                    if kind == "qq":
                        name_map.setdefault(pid, val)
                    else:
                        name_map[pid] = val
            for r in rows:
                r["a_name"] = name_map.get(r["a_id"], r["a_id"])
                r["b_name"] = name_map.get(r["b_id"], r["b_id"])
                r["tone"] = str(r.get("tone") or "")
                score = float(r.get("confidence") or 0)
                r["verified"] = (
                    "多方印证" if score >= 0.9
                    else ("只有一方说过" if score >= 0.5 else "我猜的")
                )
                r["from_text"] = time.strftime("%Y-%m-%d", time.localtime(r["from_ts"]))
            return json_response({"status": "ok", "data": {"items": rows, "total": len(rows)}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板关系失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def get_graph(self):
        """关系图谱：节点（人）+ 边（关系），给前端画图用。"""
        people = getattr(self.plugin, "people", None)
        if people is None:
            return json_response({"status": "error", "message": "人库没准备好"}, status_code=503)
        try:
            async with people._connect() as db:
                cur = await db.execute(
                    "SELECT person_id, is_unknown, status, importance, "
                    "COALESCE(last_seen, created_at) AS seen FROM people"
                )
                node_rows = [dict(r) for r in await cur.fetchall()]
                cur = await db.execute(
                    "SELECT person_id, kind, value FROM person_tags"
                )
                name_map = {}
                for t in await cur.fetchall():
                    pid, kind, val = t["person_id"], t["kind"], t["value"]
                    if kind == "qq":
                        name_map.setdefault(pid, val)
                    else:
                        name_map[pid] = val
                cur = await db.execute(
                    "SELECT a_id, b_id, rel_type, confidence, source, tone "
                    "FROM relations WHERE to_ts IS NULL"
                )
                edge_rows = [dict(r) for r in await cur.fetchall()]
            nodes = [
                {
                    "id": n["person_id"],
                    "name": name_map.get(n["person_id"], n["person_id"])[:12],
                    "unknown": bool(n.get("is_unknown") or 0),
                    "status": n.get("status") or "active",
                    "importance": round(float(n.get("importance") or 0), 2),
                }
                for n in node_rows
            ]
            edges = [
                {
                    "a": e["a_id"], "b": e["b_id"], "type": e["rel_type"],
                    "confidence": round(float(e.get("confidence") or 0), 2),
                    "source": e.get("source") or "",
                    "tone": str(e.get("tone") or ""),
                }
                for e in edge_rows
            ]
            return json_response({"status": "ok", "data": {"nodes": nodes, "edges": edges}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 图谱失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)



    async def get_quality(self):
        """数据健康度：一眼看出哪里还不干净。"""
        store = getattr(self.plugin, "store", None)
        people = getattr(self.plugin, "people", None)
        if store is None:
            return json_response({"status": "error", "message": "库没准备好"}, status_code=503)
        try:
            out: dict[str, Any] = {}
            async with store._connect() as db:
                async def one(sql: str, params=()) -> int:
                    cur = await db.execute(sql, params)
                    return int((await cur.fetchone())[0])

                out["atoms"] = await one("SELECT COUNT(*) FROM atoms")
                out["who_id_empty"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE COALESCE(who_id,'')=''"
                )
                out["who_name_empty"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE COALESCE(who_name,'')=''"
                )
                out["person_ids_empty"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE person_ids='[]' OR COALESCE(person_ids,'')=''"
                )
                out["nature_reason_empty"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE COALESCE(nature_reason,'')=''"
                )
                out["importance_low"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE importance <= 0.35"
                )
                out["expired"] = await one(
                    "SELECT COUNT(*) FROM atoms WHERE status='expired'"
                )
                # importance 分布（0.1 一档）
                cur = await db.execute(
                    "SELECT ROUND(importance, 1) AS imp, COUNT(*) FROM atoms "
                    "GROUP BY imp ORDER BY imp"
                )
                out["importance_dist"] = [
                    {"imp": float(r[0] or 0), "n": int(r[1])} for r in await cur.fetchall()
                ]
                # 定性分布
                cur = await db.execute(
                    "SELECT COALESCE(NULLIF(nature,''),'(空)') AS n, COUNT(*) "
                    "FROM atoms GROUP BY n ORDER BY 2 DESC"
                )
                out["nature_dist"] = [
                    {"nature": str(r[0]), "n": int(r[1])} for r in await cur.fetchall()
                ]
                # 类型分布
                cur = await db.execute(
                    "SELECT COALESCE(NULLIF(mtype,''),'(空)') AS m, COUNT(*) "
                    "FROM atoms GROUP BY m ORDER BY 2 DESC"
                )
                out["mtype_dist"] = [
                    {"mtype": str(r[0]), "n": int(r[1])} for r in await cur.fetchall()
                ]

            if people is not None:
                async with people._connect() as pdb:
                    async def pone(sql: str, params=()) -> int:
                        cur = await pdb.execute(sql, params)
                        return int((await cur.fetchone())[0])

                    out["people"] = await pone("SELECT COUNT(*) FROM people")
                    out["relations"] = await pone(
                        "SELECT COUNT(*) FROM relations WHERE to_ts IS NULL"
                    )
                    out["relations_me"] = await pone(
                        "SELECT COUNT(*) FROM relations WHERE a_id='me' AND to_ts IS NULL"
                    )
                    out["relations_other"] = await pone(
                        "SELECT COUNT(*) FROM relations WHERE a_id!='me' AND b_id!='me' "
                        "AND to_ts IS NULL"
                    )
                    out["tone_filled"] = await pone(
                        "SELECT COUNT(*) FROM relations WHERE COALESCE(tone,'')!='' "
                        "AND to_ts IS NULL"
                    )
                    out["tone_history"] = await pone("SELECT COUNT(*) FROM tone_history")
                    out["evidence"] = await pone("SELECT COUNT(*) FROM relation_evidence")
                    out["pending_junk"] = await pone(
                        "SELECT COUNT(*) FROM pending WHERE resolved=2"
                    )
            return json_response({"status": "ok", "data": out})
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板质量接口失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)


    # ---------- 配置 / 活化因子 ----------

    async def get_config(self):
        conf = getattr(self.plugin, "conf", None)
        if conf is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        # 读 schema 拿中文说明，面板上就显示中文而不是英文键
        schema: dict = {}
        try:
            import os as _os

            p = _os.path.join(
                _os.path.dirname(_os.path.dirname(__file__)), "_conf_schema.json"
            )
            with open(p, encoding="utf-8") as f:
                schema = json.load(f)
        except Exception as e:
            logger.debug(f"[human_like_mem] 读配置 schema 失败: {e!r}")
        items = {}
        for k, v in dict(conf).items():
            meta = schema.get(k) or {}
            t = str(meta.get("type") or "")
            if not t:
                t = (
                    "bool"
                    if isinstance(v, bool)
                    else ("int" if isinstance(v, int) else ("float" if isinstance(v, float) else "string"))
                )
            items[k] = {
                "value": v,
                "label": str(meta.get("description") or k),
                "hint": str(meta.get("hint") or ""),
                "type": t,
            }
        return json_response({"status": "ok", "data": {"items": items}})

    async def save_config(self):
        body = await request.json({}) or {}
        conf = getattr(self.plugin, "conf", None)
        if conf is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        changed = 0
        for k, v in body.items():
            if k in conf:
                conf[k] = v
                changed += 1
        try:
            conf.save_config()
        except Exception as e:
            logger.warning(f"[human_like_mem] 保存配置失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)
        return json_response({"status": "ok", "data": {"changed": changed}})

    async def list_emotions(self):
        """情绪库 + 分布。"""
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            items = await store.emotion_lib_all()
            stats = await store.emotion_stats()
            return json_response({"status": "ok", "data": {"items": items, "stats": stats}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 读情绪库失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def list_activations(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            rows = await store.list_activations(limit=300)
            items = []
            for r in rows:
                last_hit = float(r.get("last_hit_at") or 0)
                items.append(
                    {
                        "atom_id": int(r.get("atom_id") or 0),
                        "kind": r.get("kind") or "",
                        "spark": round(float(r.get("spark") or 0), 2),
                        "hit_count": int(r.get("hit_count") or 0),
                        "last_hit_text": (
                            time.strftime("%Y-%m-%d %H:%M", time.localtime(last_hit))
                            if last_hit
                            else "-"
                        ),
                        "followup": bool(r.get("followup")),
                        "note": r.get("note") or "",
                        "content": r.get("content") or "",
                        "importance": round(float(r.get("importance") or 0), 2),
                    }
                )
            return json_response(
                {"status": "ok", "data": {"items": items, "total": len(items)}}
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板活化失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def set_activation(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            aid = int(body.get("atom_id") or 0)
        except (TypeError, ValueError):
            aid = 0
        if not aid:
            return json_response({"status": "error", "message": "缺少 atom_id"}, status_code=400)
        try:
            if bool(body.get("delete")):
                await store.delete_activation(aid)
            else:
                await store.set_activation_enabled(aid, bool(body.get("enabled", True)))
            return json_response({"status": "ok"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 改活化失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)


    # ---------- 人物卡 ----------

    async def list_persons(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            cards = await store.list_person_cards(100)
            items = []
            for c in cards:
                items.append(
                    {
                        "key": c["person_key"],
                        "name": c["name"],
                        "aliases": c["aliases"],
                        "relation": c["relation"],
                        "habits": c["habits"],
                        "notes": c["notes"],
                        "updated_text": _fmt_ts(c.get("updated_at")),
                    }
                )
            return json_response({"status": "ok", "data": {"items": items}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 人物卡列表失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def update_person(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        key = str(body.get("person_key") or body.get("name") or "").strip()
        if not key:
            return json_response({"status": "error", "message": "缺少名字"}, status_code=400)
        habits = body.get("habits")
        if isinstance(habits, str) and habits.strip():
            # 允许「作息: 七点上班；饮食: 爱吃辣」这种手填格式
            parsed: dict = {}
            for seg in habits.replace("\n", "；").split("；"):
                seg = seg.strip()
                if not seg:
                    continue
                k, sep, v = seg.partition(":")
                if not sep:
                    k, sep, v = seg.partition("：")
                if sep and k.strip() and v.strip():
                    parsed[k.strip()] = v.strip()
            habits = parsed
        try:
            await store.upsert_person_card(
                key,
                name=str(body.get("name") or key),
                aliases=body.get("aliases") or [],
                relation=body.get("relation") if body.get("relation") is not None else None,
                habits=habits if isinstance(habits, dict) else None,
                notes=body.get("notes") if body.get("notes") is not None else None,
                source="panel",
            )
            return json_response({"status": "ok", "data": {"person_key": key}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 人物卡保存失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def person_alias(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        key = str(body.get("person_key") or "").strip()
        alias = str(body.get("alias") or "").strip()
        if not key or not alias:
            return json_response({"status": "error", "message": "缺少 person_key 或 alias"}, status_code=400)
        try:
            if str(body.get("action") or "add") == "remove":
                await store.remove_alias(key, alias)
            else:
                await store.upsert_person_card(
                    key,
                    aliases=[{"text": alias, "kind": str(body.get("kind") or "外号")}],
                    source="panel",
                )
            return json_response({"status": "ok"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 改称呼失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def delete_person(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        key = str(body.get("person_key") or "").strip()
        if not key:
            return json_response({"status": "error", "message": "缺少 person_key"}, status_code=400)
        try:
            ok = await store.delete_person_card(key)
            return json_response({"status": "ok" if ok else "error", "message": "" if ok else "没找到"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 删人物卡失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    # ---------- 知识库 ----------

    async def list_knowledge(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            limit = max(1, min(200, int(request.query.get("limit") or 50)))
            offset = max(0, int(request.query.get("offset") or 0))
            kind = str(request.query.get("kind") or "").strip()
        except (TypeError, ValueError):
            limit, offset, kind = 50, 0, ""
        try:
            rows = await store.recent_knowledge(500)
            if kind:
                rows = [r for r in rows if str(r.get("category") or "") == kind]
            # recent_knowledge 是倒序，这里再按 kind 过滤后切片
            rows.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
            total = len(rows)
            page = rows[offset: offset + limit]
            items = []
            for r in page:
                items.append(
                    {
                        "id": r.get("id"),
                        "category": r.get("category") or "common",
                        "subject": r.get("subject") or "",
                        "content": r.get("content") or "",
                        "source": r.get("source") or "",
                        "created_text": _fmt_ts(r.get("created_at")),
                        "use_count": r.get("use_count") or 0,
                        "mention_count": r.get("mention_count") or 0,
                        "depth": r.get("depth") or 0,
                        "confidence": float(r.get("confidence") or 0),
                    }
                )
            return json_response({"status": "ok", "data": {"items": items, "total": total}})
        except Exception as e:
            logger.warning(f"[human_like_mem] 知识列表失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def delete_knowledge(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        try:
            kid = int(body.get("id") or 0)
        except (TypeError, ValueError):
            kid = 0
        if not kid:
            return json_response({"status": "error", "message": "缺少 id"}, status_code=400)
        try:
            ok = await store.delete_knowledge(kid)
            return json_response({"status": "ok" if ok else "error", "message": "" if ok else "没找到"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 删知识失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)


    # ---------- 我不知道 ----------

    async def list_unknowns(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        try:
            status = str(request.query.get("status") or "open").strip()
            limit = max(1, min(200, int(request.query.get("limit") or 50)))
        except (TypeError, ValueError):
            status, limit = "open", 50
        try:
            rows = await store.list_unknowns(status=status, limit=limit)
            items = []
            for r in rows:
                items.append(
                    {
                        "id": r.get("id"),
                        "topic": r.get("topic") or "",
                        "asked_count": int(r.get("asked_count") or 0),
                        "source": r.get("source") or "",
                        "status": r.get("status") or "",
                        "note": r.get("note") or "",
                        "last_text": _fmt_ts(r.get("last_asked_at")),
                    }
                )
            return json_response(
                {"status": "ok", "data": {"items": items, "total": len(items)}}
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 不知道列表失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def resolve_unknown(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        topic = str(body.get("topic") or "").strip()
        if not topic:
            return json_response({"status": "error", "message": "缺少 topic"}, status_code=400)
        try:
            ok = await store.resolve_unknown(topic)
            return json_response({"status": "ok" if ok else "error", "message": "" if ok else "没找到"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 标记已学会失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)

    async def delete_unknown(self):
        store = getattr(self.plugin, "store", None)
        if store is None:
            return json_response({"status": "error", "message": "插件还没初始化"}, status_code=503)
        body = await request.json({}) or {}
        topic = str(body.get("topic") or "").strip()
        if not topic:
            return json_response({"status": "error", "message": "缺少 topic"}, status_code=400)
        try:
            ok = await store.delete_unknown(topic)
            return json_response({"status": "ok" if ok else "error", "message": "" if ok else "没找到"})
        except Exception as e:
            logger.warning(f"[human_like_mem] 删不知道失败: {e!r}")
            return json_response({"status": "error", "message": str(e)[:200]}, status_code=500)


__all__ = ["PageApi", "PAGE_API_PREFIX"]