"""Human-like Memory · 独立记忆插件。

从 livingmemory 的改造里抽出来的一套精简实现：
- 双层记忆：短时库（candidate）+ 正式库（active/dormant）
- 三级分类：谁对谁 × 什么类型 × 子类型
- 定性：玩笑/真骂/嘱托/事实/提问/情绪 + 置信度三档
- 分区：群聊按时间间隔、私聊按话题
- 回溯比对：同一个人以前说过类似的话吗
- 红线：群聊里绝不带出主人私聊和私密内容
- 纠正入口：主人说判错了就能改

不依赖 livingmemory，也不需要向量库（用 FTS）。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time

import aiosqlite
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.config.astrbot_config import AstrBotConfig

from .core import activation
from .core import selfcheck
from .core.params import SCOPE_MEMORY, ParamStore
from .core import params as params_mod

params_specs = params_mod.SPECS
from .core import classifier as classifier_mod
from .core.classifier import (
    build_atoms,
    extract_context,
    infer_fact_speaker,
    normalize_digest,
)
from .core.emotion import EMOTION_BY_CODE, classify_emotion, has_emotion_evidence
from .core.nature import resolve_full
from .core.conversation import ConversationStore
from .core import injector as injector_mod
from .core import levels
from .core import cold as cold_mod
from .core.injector import Injector, human_age
from .core.cues import CueStore
from .core.models import Atom, AtomStatus, Memory
from .core.store import MemoryStore
from .core.summarizer import Summarizer


class LingguangMemory(Star):
    """独立记忆插件。"""

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.conf = config
        self.data_dir = str(StarTools.get_data_dir("Humanlike_Memory"))
        os.makedirs(self.data_dir, exist_ok=True)
        self.memory_db = os.path.join(self.data_dir, "memory.db")
        self.conv_db = os.path.join(self.data_dir, "conversations.db")

        self.store: MemoryStore | None = None
        self.params = ParamStore(self.data_dir, SCOPE_MEMORY)
        self._eff_params: dict = {}
        self._params_ts = 0.0
        self.conv: ConversationStore | None = None
        self.summarizer: Summarizer | None = None
        self.injector: Injector | None = None
        self.cues: CueStore | None = None
        self._loop_task: asyncio.Task | None = None
        self._last_ask = 0.0
        # 底色判断的会话级冷却
        self._tone_checked: dict[str, float] = {}
        self._backfill_seen: set[str] = set()
        # 睡眠强化
        self._sleeping = False
        self._wake_count = 0
        self._wake_window_start = 0.0
        self._sleep_task: asyncio.Task | None = None
        # 活化因子：活跃时间 / 主动消息节流
        self._last_activity_ts = time.time()
        self._last_proactive_ts = 0.0
        self._proactive_count = 0
        self._last_proactive_day = ""

    # ---------- 配置 ----------

    def _eff(self, key: str, default):
        """实际生效值：共享参数 > 配置 > 默认。"""
        try:
            if key in self._eff_params:
                return self._eff_params[key]
        except Exception:
            pass
        return self.conf.get(key, default)

    async def _refresh_params(self) -> None:
        try:
            self._eff_params = await self.params.all_effective(
                {
                    "inject_max_chars": self.conf.get("inject_max_chars", 1500),
                    "recall_top_k": self.conf.get("recall_top_k", 8),
                    "hot_memory_count": self.conf.get("hot_memory_count", 3),
                    "archive_keep_days": self.conf.get("archive_keep_days", 180),
                    "staging_ttl_hours": self.conf.get("staging_ttl_hours", 48),
                    "ttl_scale": self.conf.get("ttl_scale", 1.0),
                }
            )
            self._params_ts = time.time()
            if self.store is not None:
                self.store.config = self._cfg()
        except Exception as e:
            logger.debug(f"[human_like_mem] 读共享参数失败: {e!r}")

    def _cfg(self) -> dict:
        return {
            "archive_keep_days": float(self._eff("archive_keep_days", 180) or 180),
            "ttl_scale": float(self._eff("ttl_scale", 1.0) or 1.0),
            "staging_enabled": bool(self.conf.get("staging_enabled", True)),
            "staging_ttl_hours": float(self._eff("staging_ttl_hours", 48) or 48),
            "staging_similarity_threshold": float(
                self.conf.get("staging_similarity_threshold", 0.85) or 0.85
            ),
            "importance_drop_threshold": float(
                self.conf.get("importance_drop_threshold", 0.3) or 0.3
            ),
            "dormant_keep_days": float(self.conf.get("dormant_keep_days", 7) or 7),
            "promote_min_reinforce": int(self.conf.get("promote_min_reinforce", 2) or 2),
            "promote_min_confidence": float(
                self.conf.get("promote_min_confidence", 0.8) or 0.8
            ),
            "staging_recall_penalty": float(
                self.conf.get("staging_recall_penalty", 0.5) or 0.5
            ),
            "group_partition_gap_minutes": int(
                self.conf.get("group_partition_gap_minutes", 15) or 15
            ),
            "backfill_enabled": bool(self.conf.get("backfill_enabled", True)),
            "backfill_lookback_days": float(
                self.conf.get("backfill_lookback_days", 30) or 30
            ),
        }

    @property
    def owner_name(self) -> str:
        """主人叫什么。迁移过来的老记忆没有 who_id，靠名字认。"""
        return str(self.conf.get("owner_name", "") or "").strip()

    @property
    def owner_id(self) -> str:
        qq = str(self.conf.get("owner_qq") or "").strip()
        if qq:
            return qq
        try:
            cfg = self.context.get_config() or {}
            for a in cfg.get("admins_id") or []:
                a = str(a).strip()
                if a and a != "astrbot":
                    return a
        except Exception:
            pass
        return ""

    def _is_owner(self, event: AstrMessageEvent) -> bool:
        owner = self.owner_id
        if not owner:
            return True
        try:
            return str(event.get_sender_id() or "") == owner
        except Exception:
            return False

    # ---------- 生命周期 ----------

    async def initialize(self) -> None:
        self.store = MemoryStore(self.memory_db, self._cfg())
        await self.store.initialize()
        try:
            await self._refresh_params()
        except Exception as e:
            logger.debug(f"[human_like_mem] 初始化共享参数失败: {e!r}")
        # 名字配置：各模块的正则从这里取，不写死具体角色
        try:
            from .core import names as _names

            _names.set_names(
                bot_names=list(self._bot_names()),
                owner_name=self.owner_name,
                owner_aliases=[
                    x.strip()
                    for x in re.split(r"[,，、\s]+", str(self.conf.get("owner_aliases") or ""))
                    if x.strip()
                ],
            )
        except Exception as e:
            logger.debug(f"[human_like_mem] 名字配置失败: {e!r}")
        self.conv = ConversationStore(self.conv_db)
        await self.conv.initialize()
        self.summarizer = Summarizer(self.context, self._cfg())
        self.injector = Injector(self._cfg())
        try:
            activation.set_monthly_hint(bool(self.conf.get("monthly_date_hint", True)))
        except Exception:
            pass
        # 短期未完成线索（和 atoms 同一个库，独立表）
        self.cues = CueStore(self.memory_db)
        await self.cues.initialize()

        # 语义检索（可选）：装了 Ollama + bge-m3 且建过索引才启用
        await self._init_semantic()

        # 人际关系库（跟事件库物理分开）
        try:
            from .core.people import PeopleStore

            self.people_db_path = os.path.join(self.data_dir, "people.db")
            self.people = PeopleStore(self.people_db_path, self._cfg())
            await self.people.initialize()
            logger.info(f"[human_like_mem] 人库已接上: {self.people_db_path}")
        except Exception as e:
            self.people = None
            logger.warning(f"[human_like_mem] 人库初始化失败（不影响记忆功能）: {e!r}")

        # 面板 API（页面在 views/dashboard/）
        try:
            from .core.page_api import PageApi

            self.page_api = PageApi(self)
            self.page_api.register_routes()
            logger.info("[human_like_mem] 面板 API 已注册")
        except Exception as e:
            logger.warning(f"[human_like_mem] 面板 API 注册失败（不影响记忆功能）: {e!r}")

        self._loop_task = asyncio.create_task(self._loop(), name="lingguang-mem-loop")
        logger.info(
            f"[human_like_mem] 已启动 | 库: {self.memory_db} | "
            f"暂存 {self._cfg()['staging_ttl_hours']:.0f}h"
        )

    async def _init_semantic(self) -> None:
        """按配置决定要不要开语义检索。失败一律降级为纯关键词，不抛。"""
        mode = str(self.conf.get("semantic_enabled", "auto") or "auto").strip().lower()
        if mode == "off":
            logger.info("[human_like_mem] 语义检索：按配置关闭")
            return
        if self.store is None:
            return
        try:
            from .core.semantic import EmbeddingClient, VectorIndex

            client = EmbeddingClient(
                base_url=str(self.conf.get("semantic_base_url", "http://127.0.0.1:11434")),
                model=str(self.conf.get("semantic_model", "bge-m3")),
            )
            if not await client.available():
                if mode == "on":
                    logger.warning(
                        "[human_like_mem] 语义检索开着但 Ollama 不可用，本次退回纯关键词"
                    )
                else:
                    logger.info("[human_like_mem] 没检测到 Ollama，语义检索自动跳过")
                return

            index = VectorIndex(self.memory_db)
            await index.initialize()
            if not await index.load():
                logger.info(
                    "[human_like_mem] 还没有向量索引；跑 tools/build_embeddings.py 建一次就能用上"
                )
                self.store.embedding_client = client
                self.store.vector_index = index
                return

            self.store.embedding_client = client
            self.store.vector_index = index
            logger.info(
                f"[human_like_mem] 语义检索已启用（{self.conf.get('semantic_model', 'bge-m3')}）"
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 语义检索初始化失败，退回纯关键词: {e!r}")

    async def terminate(self) -> None:
        task = self._loop_task
        self._loop_task = None
        if task and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            except Exception:
                pass
        logger.info("[human_like_mem] 已停止")

    async def _loop(self) -> None:
        """后台：定期总结 + 生命周期 + 问主人。"""
        await asyncio.sleep(int(self.conf.get("startup_delay_seconds", 90) or 90))
        while True:
            try:
                await self._maintain()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[human_like_mem] 维护出错: {e!r}")
            await asyncio.sleep(int(self.conf.get("maintain_interval_minutes", 10) or 10) * 60)

    async def _maintain(self) -> None:
        if self.store is None or self.conv is None:
            return
        # 1. 生命周期：暂存 → 待定 / 正式 → 遗忘库 / 遗忘库 → 真删
        try:
            await self.store.expire_stale()
            await self.store.purge_dormant()
            await self.store.purge_archived()
        except Exception as e:
            logger.warning(f"[human_like_mem] 生命周期处理失败: {e!r}")
        # 1.5 人原子也会冷下去（但不删，没关系的人依然在库里）
        try:
            if self.people is not None:
                await self.people.decay_people(
                    quiet_days=float(self.conf.get("people_quiet_days", 7) or 7),
                    archive_days=float(self.conf.get("people_archive_days", 90) or 90),
                )
        except Exception as e:
            logger.debug(f"[human_like_mem] 人原子衰减失败: {e!r}")
        # 1.8 定时重判暂存区：够条件就转正，别让它干等到期
        try:
            await self.store.promote_candidates()
        except Exception as e:
            logger.debug(f"[human_like_mem] 定时重判失败: {e!r}")
        # 1.9 定性/情绪兜底：规则拿不准的，交给模型判一批
        try:
            await self._classify_pending()
        except Exception as e:
            logger.debug(f"[human_like_mem] 模型定性失败: {e!r}")
        # 2. 给新记忆补向量（语义检索开着才做）
        try:
            await self._index_missing_vectors()
        except Exception as e:
            logger.warning(f"[human_like_mem] 补向量失败: {e!r}")
        # 3. 问主人
        try:
            await self._ask_owner()
        except Exception as e:
            logger.warning(f"[human_like_mem] 问主人失败: {e!r}")
        # 4. 自主整理：偶尔翻翻最近记下的东西，想一遍（不写记忆，只留感想）
        try:
            await self._self_review()
        except Exception as e:
            logger.debug(f"[human_like_mem] 自主整理失败: {e!r}")
        # 5. 睡眠强化：到点了就后台整理 + 强化记忆
        try:
            await self._maybe_sleep()
        except Exception as e:
            logger.debug(f"[human_like_mem] 睡眠强化触发失败: {e!r}")
        # 6. 冷活化：空闲时突然想起一件事，可能主动发消息
        try:
            await self._cold_sparks()
        except Exception as e:
            logger.debug(f"[human_like_mem] 冷活化失败: {e!r}")

    async def _self_review(self) -> None:
        """自主整理记忆：偶尔把最近动过的记忆翻出来想一遍，感想写进 thoughts.jsonl。

        合并自 lingguang_mind 的「整理记忆」动作——现在这是记忆插件自己该会的事。
        只写感想、不改记忆，风险低；间隔和开关都在配置里。
        """
        if not bool(self.conf.get("self_review_enabled", True)):
            return
        if self.store is None:
            return
        interval = max(1.0, float(self.conf.get("self_review_interval_hours", 6) or 6)) * 3600
        state_path = os.path.join(self.data_dir, "self_review_state.json")
        try:
            if os.path.isfile(state_path):
                last = float(json.load(open(state_path, encoding="utf-8")).get("last") or 0)
                if time.time() - last < interval:
                    return
        except Exception:
            pass
        try:
            atoms = await self.store.recent_atoms(
                hours=float(self.conf.get("self_review_lookback_hours", 72) or 72),
                limit=int(self.conf.get("self_review_atoms", 12) or 12),
            )
        except Exception as e:
            logger.debug(f"[human_like_mem] 自主整理取记忆失败: {e!r}")
            return
        if not atoms:
            return
        recent = "\n".join(
            f"- [{a.nature or '?'}] {str(a.content)[:60]}" for a in atoms
        )
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        try:
            resp = await provider.text_chat(
                prompt=(
                    "你刚翻了翻自己最近记住的事：\n\n"
                    f"{recent}\n\n"
                    "用两三句说人话：这些天你记住了什么、有没有发现什么规律、"
                    "有没有哪条记错了该改。不用改记忆，只是自己想一遍。"
                ),
                contexts=[],
            )
            thought = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as e:
            logger.debug(f"[human_like_mem] 自主整理生成失败: {e!r}")
            return
        if not thought:
            return
        try:
            path = os.path.join(self.data_dir, "thoughts.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(
                    {"ts": time.time(), "thought": thought[:600]}, ensure_ascii=False
                ) + "\n")
            json.dump({"last": time.time()}, open(state_path, "w", encoding="utf-8"))
            logger.info(f"[human_like_mem] 自主整理了一次：{thought[:50]}")
        except Exception as e:
            logger.debug(f"[human_like_mem] 写自主整理感想失败: {e!r}")

    # ---------- 相关性识别（这句话是不是对我说的 / 和我有没有关系） ----------

    def _bot_names(self) -> set[str]:
        names = {str(self.conf.get("bot_name") or "").strip()}
        raw = str(self.conf.get("bot_aliases") or "")
        for a in re.split(r"[,，、\s]+", raw):
            a = a.strip()
            if a:
                names.add(a)
        names.discard("")
        return names

    def _bot_qq(self) -> str:
        return str(self.conf.get("bot_qq") or "").strip()

    def _is_at_me(self, event: AstrMessageEvent) -> bool:
        """消息里有没有 @ 我。"""
        names = self._bot_names()
        qq = self._bot_qq()
        try:
            from astrbot.core.message.components import At, AtAll

            for comp in event.get_messages() or []:
                if isinstance(comp, AtAll):
                    continue  # @全体 不算直接对我
                if isinstance(comp, At):
                    if qq and str(comp.qq) == qq:
                        return True
                    nm = str(getattr(comp, "name", "") or "").strip()
                    if nm and nm in names:
                        return True
        except Exception:
            pass
        return False

    def _text_mentions_me(self, text: str) -> bool:
        names = self._bot_names()
        if not names:
            return False
        t = str(text or "")
        return any(n in t for n in names if n)

    async def _detect_relevance(self, msgs: list[dict]) -> str:
        """这段对话和我的关系：direct / mention / about / unrelated。"""
        if any(bool((m.get("metadata") or {}).get("at_me")) for m in msgs):
            return "direct"
        if any(bool((m.get("metadata") or {}).get("mentions_me")) for m in msgs):
            return "mention"
        if bool(self.conf.get("relevance_llm_check", True)):
            return await self._llm_relevance(msgs)
        return "unrelated"

    async def _llm_relevance(self, msgs: list[dict]) -> str:
        """没 @ 没名字的，让模型判这段是不是在说我的事。"""
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return "unrelated"
        lines = "\n".join(
            f"{m.get('sender_name') or m.get('sender_id')}: {str(m.get('content') or '')[:80]}"
            for m in msgs[-12:]
        )
        try:
            name = str(self.conf.get("bot_name") or "我").strip() or "我"
            resp = await provider.text_chat(
                prompt=(
                    f"下面是一段群聊记录，判断这段对话和「{name}」有没有关系：\n"
                    f"{lines}\n\n"
                    f"- about：在说{name}的事、或和她有关（哪怕没提她名字，比如用「她」「那只鱼」代称）\n"
                    "- unrelated：和她完全无关，只是群里的闲聊\n"
                    '只输出 JSON：{"relevance":"about" 或 "unrelated"}'
                ),
                contexts=[],
            )
            raw = str(getattr(resp, "completion_text", "") or "").strip()
            obj = self._parse_json_obj(raw)
            rel = str(obj.get("relevance") or "").strip()
            return rel if rel in ("about", "unrelated") else "unrelated"
        except Exception as e:
            logger.debug(f"[human_like_mem] 相关性判定失败: {e!r}")
            return "unrelated"

    def _fast_relevance(self, event: AstrMessageEvent, content: str) -> str:
        """注入门槛用的快速相关性（不调 LLM）：direct / mention / other。"""
        if self._is_at_me(event):
            return "direct"
        if self._text_mentions_me(content):
            return "mention"
        return "other"

    async def _mentioned_people_ids(self, query: str) -> set[str]:
        """从当前消息里找提到的人名，返回 person_id 集合。"""
        q = str(query or "").strip()
        if not q or not getattr(self, "people_db_path", ""):
            return set()
        out: set[str] = set()
        try:
            uri = f"file:{self.people_db_path.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT person_id, value FROM person_tags "
                    "WHERE kind IN ('real_name','nickname','alias') AND value != '' LIMIT 2000"
                )
                rows = await cur.fetchall()
            for pid, name in rows:
                name = str(name or "").strip()
                if name and len(name) >= 2 and name in q:
                    out.add(str(pid))
        except Exception:
            pass
        return out

    def _rank_by_people(self, atoms: list[Atom], mentioned: set[str]) -> list[Atom]:
        """提到的人相关的原子排前面。"""
        def key(a: Atom) -> tuple:
            hit = (a.who_id in mentioned) or any(p in mentioned for p in (a.person_ids or []))
            return (0 if hit else 1, -float(a.importance or 0))
        return sorted(atoms, key=key)

    async def _promote_recalled(self, atoms: list[Atom], mentioned: set[str]) -> int:
        """高相关（人相关 或 重要度≥0.75）的长期记忆刷 last_access，提进热区。"""
        if self.store is None:
            return 0
        n = 0
        for a in atoms:
            if str(a.status or "") != "active":
                continue
            hit = bool(mentioned) and (
                (a.who_id in mentioned) or any(p in mentioned for p in (a.person_ids or []))
            )
            if hit or float(a.importance or 0) >= 0.75:
                if await self.store.promote_to_hot(a.atom_id):
                    n += 1
        return n

    # ---------- 睡眠强化 ----------

    def _in_sleep_window(self) -> bool:
        """当前是否在睡眠时段。sleep_hours 形如 '1-5'（含跨零点如 '23-6'）。"""
        raw = str(self.conf.get("sleep_hours", "1-5") or "1-5")
        try:
            a, b = raw.split("-")
            start, end = int(a.strip()), int(b.strip())
        except Exception:
            start, end = 1, 5
        hour = time.localtime().tm_hour
        if start <= end:
            return start <= hour < end
        return hour >= start or hour < end

    def _sleep_state_path(self) -> str:
        return os.path.join(self.data_dir, "sleep_state.json")

    def _load_sleep_state(self) -> dict:
        try:
            if os.path.isfile(self._sleep_state_path()):
                return json.load(open(self._sleep_state_path(), encoding="utf-8"))
        except Exception:
            pass
        return {}

    def _save_sleep_state(self, state: dict) -> None:
        try:
            json.dump(state, open(self._sleep_state_path(), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        except Exception as e:
            logger.debug(f"[human_like_mem] 存睡眠状态失败: {e!r}")

    def _note_wake(self, event: AstrMessageEvent) -> None:
        """睡眠中收到主人消息就计数，连续达到阈值（10 分钟 ≥7 条）→ 强制唤醒。"""
        if not self._sleeping:
            return
        try:
            if str(event.get_sender_id() or "") != self.owner_id:
                return
        except Exception:
            return
        now = time.time()
        window = int(self.conf.get("wake_window_minutes", 10) or 10) * 60
        threshold = int(self.conf.get("wake_threshold", 7) or 7)
        if now - self._wake_window_start > window:
            self._wake_count = 0
            self._wake_window_start = now
        self._wake_count += 1
        if self._wake_count >= threshold:
            self._sleeping = False
            self._wake_count = 0
            logger.info("[human_like_mem] 主人连续 %d 条，强制唤醒" % threshold)

    # ---------- 活化因子：记忆自己冒出来 ----------

    async def _seed_activations(self, atoms: list[Atom]) -> None:
        """新建记忆时，把「揪着心」的那几条挂上火花。"""
        if self.store is None or not bool(self.conf.get("activation_enabled", True)):
            return
        for a in atoms or []:
            aid = int(getattr(a, "atom_id", 0) or 0)
            if not aid:
                continue
            seed = activation.seed_for(str(a.content or ""))
            if not seed:
                continue
            try:
                # 这条可能已经被排成「复习」了；火花优先级更高，直接顶掉
                await self.store.upgrade_review_activation(
                    aid,
                    kind=seed["kind"],
                    spark=seed["spark"],
                    followup=seed["followup"],
                    note=seed["note"],
                )
            except Exception as e:
                logger.debug(f"[human_like_mem] 挂火花失败: {e!r}")

    def _review_not_due(self, row: dict) -> bool:
        """复习种子还没到点 → 先别想起。"""
        try:
            next_at = float(row.get("next_at") or 0)
        except (TypeError, ValueError):
            next_at = 0.0
        return next_at > 0 and next_at > time.time()

    def _next_review_for(self, row: dict) -> float:
        """命中之后排下一次复习；不是复习种子就返回 0（不动 next_at）。"""
        try:
            if not int(row.get("review") or 0):
                return 0.0
        except (TypeError, ValueError):
            return 0.0
        try:
            lv = int(row.get("review_level") or 0) or int(row.get("level") or 0)
        except (TypeError, ValueError):
            lv = 3
        return levels.next_review_at(lv, time.time())

    def _activation_params(self) -> dict:
        return {
            "cd_min": float(self.conf.get("cooldown_min_days", 0.5) or 0.5),
            "cd_max": float(self.conf.get("cooldown_max_days", 30.0) or 30.0),
            "prob": max(
                0.0,
                min(1.0, float(self.conf.get("activation_prob_factor", 1.0) or 1.0)),
            ),
            # 热/冷的整体概率基数（热提高、冷压低）
            "hot_base": max(0.0, float(self.conf.get("hot_prob_base", 1.6) or 1.6)),
            "cold_base": max(0.0, float(self.conf.get("cold_prob_base", 0.45) or 0.45)),
            # 重要性 → 概率的指数陡峭度
            # 相关性：越是「对她说/提到她」的记忆，越容易被想起（热活化新自变量）
            "k_hot": float(self.conf.get("imp_exp_k_hot", 2.2) or 2.2),
            "k_cold": float(self.conf.get("imp_exp_k_cold", 2.8) or 2.8),
            "rel_weights": str(
                self.conf.get("hot_relevance_weights")
                or activation.DEFAULT_RELEVANCE_WEIGHTS
            ),
        }

    def _relevance_factor_of(self, row: dict, weights: str = "") -> float:
        """从活化行里读相关性，换算成概率倍率。"""
        try:
            md = json.loads(str(row.get("metadata") or "{}"))
            rel = str(md.get("relevance") or "")
        except Exception:
            rel = ""
        spec = weights or str(
            self.conf.get("hot_relevance_weights") or activation.DEFAULT_RELEVANCE_WEIGHTS
        )
        return activation.relevance_factor(rel, spec)

    async def _total_atoms_cached(self) -> int:
        """记忆总条数（缓存 2 分钟），注入时告诉她「脑子里一共多少条」。"""
        cache = getattr(self, "_total_atoms_cache", None)
        now = time.time()
        if cache and now - cache[0] < 120:
            return cache[1]
        try:
            n = await self.store.count_atoms() if self.store is not None else 0
        except Exception as e:
            logger.debug(f"[human_like_mem] 统计记忆总数失败: {e!r}")
            n = 0
        self._total_atoms_cache = (now, n)
        return n

    # ---------- 定性 / 情绪：规则 + 模型兜底 ----------

    async def _queue_uncertain(self, atoms: list[Atom]) -> None:
        """定性或情绪拿不准的原子，排进模型兜底队列。"""
        if self.store is None:
            return
        if not bool(self.conf.get("llm_classify_enabled", True)):
            return
        for a in atoms or []:
            aid = int(getattr(a, "atom_id", 0) or 0)
            if not aid:
                continue
            nconf = float(getattr(a, "nature_conf", 0) or 0)
            econf = float(getattr(a, "emotion_conf", 0) or 0)
            if nconf < 0.60 or econf < 0.60:
                try:
                    await self.store.queue_classify(aid, kind="both")
                except Exception as e:
                    logger.debug(f"[human_like_mem] 入定性队列失败: {e!r}")

    async def _classify_pending(self) -> int:
        """模型兜底：一次判一批（默认 10 条），结果回写。返回处理条数。"""
        if self.store is None:
            return 0
        if not bool(self.conf.get("llm_classify_enabled", True)):
            return 0
        limit = max(1, int(self.conf.get("llm_classify_per_run", 10) or 10))
        try:
            batch = await self.store.next_classify_batch(limit)
        except Exception as e:
            logger.debug(f"[human_like_mem] 取定性队列失败: {e!r}")
            return 0
        if not batch:
            return 0
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return 0

        lines = "\n".join(
            f'{r["aid"]}|{str(r["content"] or "")[:80]}'
            for r in batch
        )
        prompt = (
            "给下面每条记忆判两个标签，只输出 JSON 数组，不要解释。\n"
            "nature 只能取：fact 陈述 / question 提问 / request 嘱托 / promise 承诺 / "
            "praise 夸奖 / tease 调侃（善意地损） / blame 批评（指出问题） / "
            "scold 真骂（脏字攻击） / emotion 情绪 / joke 玩笑。\n"
            "emotion 只能取下面之一（**默认 neutral 中性**）：" + "、".join(
                f"{e}" for e in (
                    "joy 快乐", "excitement 兴奋", "contentment 满足", "affection 温暖",
                    "amusement 好笑", "pride 得意", "relief 安心", "gratitude 感激", "hope 期待",
                    "sadness 悲伤", "loneliness 孤独", "disappointment 失落", "hurt 委屈",
                    "guilt 愧疚", "shame 羞耻", "regret 后悔", "missing 想念",
                    "anger 愤怒", "annoyance 烦躁", "resentment 怨气", "jealousy 嫉妒", "contempt 不屑",
                    "fear 恐惧", "anxiety 焦虑", "worry 担心", "insecurity 不安",
                    "surprise 惊讶", "confusion 困惑", "disgust 厌恶",
                    "fatigue 疲惫", "calm 平静", "boredom 无聊", "embarrassment 尴尬",
                    "shyness 害羞", "tenderness 心疼", "curiosity 好奇", "nostalgia 怀念",
                    "neutral 中性",
                )
            ) + "。\n"
            "情绪怎么判（最重要，别判多了）：\n"
            "- **默认 neutral**。只有这句话里真的有人把情绪表现出来（情绪词、感叹、骂人、撒娇、哭腔、笑）才标别的；\n"
            "- 只是陈述事实、提要求、传话、记约定 → neutral，哪怕事情本身让人烦、让人担心；\n"
            "- 不要按处境替人推测情绪：「他要上十小时班」≠ 疲惫，「她要求改图」≠ 烦躁；\n"
            "- 强度低、拿不准 → neutral。\n"
            "ev：从原文里原样摘 1~6 个字，必须是表现情绪的那几个字，且能在原文里一字不差找到；"
            "neutral 时给空字符串 \"\"。\n"
            f"emotion_who 是谁的情绪：me（{str(self.conf.get('bot_name') or '她自己')}）/ owner（主人）/ other（别人）。\n"
            "intensity 强度 0-1。\n"
            "level 这条有多重要，0~5：0 不可忘 / 1 随口一句 / 2 细节 / 3 平常事实 / "
            "4 在意的事 / 5 关键。拿不准就按 3。\n"
            "另外，每条再**归纳**一下（不是抄原文，能省字就省字）：\n"
            "- subject：事情的主体，一句话说清谁做了什么/发生了什么（≤20 字）\n"
            "- who_main：主要人物（人名；没有具体人就填 me/owner/other）\n"
            "- when：原文里出现的时间，照抄（如 \"12-03 14:40\"、\"昨天\"、\"2026-11-25\"）；没有就空字符串\n"
            "- participants：参与的人名（最多 5 个，只写原文出现过的名字）\n"
            "- relations：这次体现出的人物关系，数组 [{\"a\":\"甲\",\"b\":\"乙\",\"rel\":\"关系\"}]，"
            "关系取：家人/情侣/朋友/同事/上下级/同学/陌生人/主仆；看不出就 []\n"
            '输出：[{"id":123,"nature":"tease","emotion":"hurt","ev":"委屈死了",'
            '"emotion_who":"me","intensity":0.4,"level":2,'
            '"subject":"他约我周末去唱歌","who_main":"他","when":"12-03",'
            '"participants":["他","我"],"relations":[{"a":"他","b":"我","rel":"朋友"}]}]\n\n'
            f"记忆：\n{lines}"
        )
        try:
            resp = await provider.text_chat(prompt=prompt, contexts=[])
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[human_like_mem] 模型定性失败: {e!r}")
            for r in batch:
                await self.store.finish_classify(int(r["qid"]), False, str(e)[:100])
            return 0

        import json as _json

        arr: list = []
        try:
            i, j = raw.find("["), raw.rfind("]")
            if i >= 0 and j > i:
                arr = _json.loads(raw[i: j + 1])
        except Exception:
            arr = []
        by_id = {int(x.get("id") or 0): x for x in arr if isinstance(x, dict)}
        done = 0
        for r in batch:
            aid = int(r["aid"])
            item = by_id.get(aid)
            qid = int(r["qid"])
            if not item:
                await self.store.finish_classify(qid, False, "模型没给这一条")
                continue
            try:
                nature = str(item.get("nature") or "").strip()
                emotion = str(item.get("emotion") or "").strip()
                who = str(item.get("emotion_who") or "").strip()
                intensity = float(item.get("intensity") or 0.4)
                # 守卫：模型标了非中性，但原文里既找不到情绪词、也摘不出证据 → 拉回中性
                content = str(r["content"] or "")
                ev = str(item.get("ev") or "").strip()
                guarded = False
                if emotion and emotion != "neutral":
                    proven = has_emotion_evidence(content, emotion) or (
                        bool(ev) and ev in content
                    )
                    if not proven:
                        emotion = "neutral"
                        intensity = 0.0
                        who = ""
                        guarded = True
                if nature:
                    await self.store.update_nature(
                        aid, nature, reason="模型兜底判定", changed_by="llm"
                    )
                if emotion:
                    await self.store.set_emotion(
                        aid,
                        emotion,
                        0.55 if guarded else 0.75,
                        {
                            "who": who or "other",
                            "intensity": intensity,
                            "by": "llm-guard" if guarded else "llm",
                        },
                    )
                    # 情绪以类别为准，valence/arousal 跟着类别走（主从关系）
                    try:
                        meta = EMOTION_BY_CODE.get(emotion) or {}
                        if meta:
                            await self.store.set_affect(
                                aid,
                                float(meta.get("valence") or 0.0),
                                float(meta.get("arousal") or 0.3),
                            )
                    except Exception as e:
                        logger.debug(f"[human_like_mem] 同步情绪数值失败: {e!r}")
                # 模型也参与定档（level_by=llm，之后规则不再覆盖）
                try:
                    lv = item.get("level")
                    if lv is not None and str(lv).strip() != "":
                        await self.store.set_level(
                            aid, int(lv), by="llm", reason="模型判定"
                        )
                except (TypeError, ValueError):
                    pass
                # 归纳：谁、什么时候、什么事、人物关系
                try:
                    digest = normalize_digest(item)
                    if digest:
                        await self.store.merge_nature_meta(aid, {"digest": digest})
                except Exception as e:
                    logger.debug(f"[human_like_mem] 存归纳失败: {e!r}")
                await self.store.finish_classify(qid, True, f"{nature}/{emotion}")
                done += 1
            except Exception as e:
                await self.store.finish_classify(qid, False, str(e)[:100])
        if done:
            logger.info(f"[human_like_mem] 模型定性 {done} 条")
        return done

    async def _resleep_reclassify(self, n: int = 10) -> int:
        """睡眠重判：随机抽 10 条，重新安排置信度和标签。"""
        if self.store is None:
            return 0
        if not bool(self.conf.get("sleep_reclassify_enabled", True)):
            return 0
        try:
            atoms = await self.store.random_atoms(n)
        except Exception as e:
            logger.debug(f"[human_like_mem] 抽取重判记忆失败: {e!r}")
            return 0
        changed = 0
        for a in atoms:
            if not self._sleeping:
                break
            try:
                r = resolve_full(str(a.mtype or "fact"), str(a.content or ""))
                emo = classify_emotion(
                    str(a.content or ""),
                    nature=str(r["nature"]),
                    valence=float(a.valence or 0),
                    arousal=float(a.arousal or 0),
                    speaker=str(a.who_name or ""),
                    target=str((r.get("meta") or {}).get("target") or ""),
                )
                if r["nature"] != str(a.nature or ""):
                    await self.store.update_nature(
                        a.atom_id,
                        str(r["nature"]),
                        reason=f"睡眠重判：{r['reason']}",
                        changed_by="sleep",
                    )
                    changed += 1
                cur_conf = float(getattr(a, "emotion_conf", 0) or 0)
                new_conf = float(emo["conf"])
                # 规则置信不如已有的（比如模型判过的），就别覆盖回去
                if new_conf >= cur_conf or not str(getattr(a, "emotion", "") or ""):
                    await self.store.set_emotion(
                        a.atom_id,
                        str(emo["emotion"]),
                        new_conf,
                        {
                            "secondary": emo.get("secondary") or [],
                            "intensity": emo.get("intensity") or 0.0,
                            "who": emo.get("who") or "",
                            "by": "sleep",
                        },
                    )
            except Exception as e:
                logger.debug(f"[human_like_mem] 睡眠重判失败 #{getattr(a, 'atom_id', 0)}: {e!r}")
        if changed:
            logger.info(f"[human_like_mem] 睡眠重判：抽 {len(atoms)} 条，改判 {changed} 条")
        return changed

    def _activation_subject(self, act: dict) -> tuple[str, str]:
        """判断一条被活化的记忆说的是谁（主人 / 自己 / 别人），免得把别人的事说成自己的。"""
        who_id = str(act.get("who_id") or "").strip()
        who_name = str(act.get("who_name") or "").strip()
        content = str(act.get("content") or "").strip()
        owner_id = str(self.owner_id or "").strip()
        try:
            from .core import names as names_mod
        except Exception:
            names_mod = None
        is_owner = bool(who_id and owner_id and who_id == owner_id)
        is_bot = False
        if names_mod is not None:
            is_owner = is_owner or names_mod.is_owner_name(who_name)
            is_bot = names_mod.is_bot_name(who_name)
        # 旧记忆有时没有 who_name/who_id：靠开头名字猜一下
        if not who_id and not who_name and names_mod is not None:
            for nm in sorted(names_mod.owner_names(), key=len, reverse=True):
                if nm and content.startswith(nm):
                    is_owner, who_name = True, nm
                    break
            if not is_owner:
                for nm in sorted(names_mod.bot_names(), key=len, reverse=True):
                    if nm and content.startswith(nm):
                        is_bot, who_name = True, nm
                        break
        if is_owner:
            label = "主人" + (f"（{who_name}）" if who_name and who_name != "主人" else "")
            return "owner", label
        if is_bot or (not who_id and not is_owner):
            label = "你自己" + (f"（{who_name}）" if who_name else "")
            return "self", label
        if who_name:
            return "other", f"「{who_name}」"
        return "unknown", "不确定是谁"

    def _subject_hint(self, act: dict) -> str:
        kind, label = self._activation_subject(act)
        if kind == "owner":
            return (
                f"这件事的主角是{label}，不是你自己。不要把主人的经历、病痛说成你自己的；"
                "原文没有说现在的结果，就不要替主人编（比如「现在好多了」「已经好了」）。"
                "只照原文事实说，不要改谁对谁做了什么。"
            )
        if kind == "other":
            return (
                f"这件事的主角是{label}，不是你自己，也不是主人；"
                "不要把他/她的事说成你自己的。只照原文事实说，不要改谁对谁做了什么。"
            )
        if kind == "self":
            return (
                "这件事的主角是你自己；用第一人称说，但不要编记忆里没有的事。"
                "只照原文事实说，不要改谁对谁做了什么。"
            )
        return "先看清这件事的主角是谁；不要把别人的事说成你自己的。"

    @staticmethod
    def _is_skip_like(text: str) -> bool:
        """模型没按约定只回 SKIP、而是解释“不说了”时，也当作跳过。"""
        s = re.sub(r"\s+", "", str(text or ""))
        if not s:
            return True
        if s.upper().startswith("SKIP"):
            return True
        return any(
            s.startswith(p) or p in s[:24]
            for p in (
                "不用提", "不需要提", "没必要提", "不必提", "不提了",
                "还是不说了", "算了不说了", "不用说了",
            )
        )

    async def _hot_spark(self, event: AstrMessageEvent) -> str:
        """聊天中突然想起一条：返回要注入的提示词片段（空串 = 没想起）。"""
        if self.store is None:
            return ""
        if not bool(self.conf.get("activation_enabled", True)):
            return ""
        if not bool(self.conf.get("hot_activation_enabled", True)):
            return ""
        p_cfg = self._activation_params()
        try:
            rows = await self.store.list_activations(kind="hot", limit=60)
        except Exception as e:
            logger.debug(f"[human_like_mem] 取热活化失败: {e!r}")
            return ""
        sid = str(getattr(event, "unified_msg_origin", "") or "")
        for r in rows:
            if self._review_not_due(r):
                continue
            imp = float(r.get("importance") or 0.5)
            cd = activation.cooldown_days(imp, cd_min=p_cfg["cd_min"], cd_max=p_cfg["cd_max"])
            p = (
                activation.hit_probability(
                    float(r.get("spark") or 0.0),
                    hit_count=int(r.get("hit_count") or 0),
                    last_hit_at=float(r.get("last_hit_at") or 0.0),
                    cd_days=cd,
                )
                * p_cfg["prob"]
                * p_cfg["hot_base"]
                * activation.importance_factor(imp, k=p_cfg["k_hot"])
                * self._relevance_factor_of(r, p_cfg["rel_weights"])
                * activation.proximity_factor(
                    str(r.get("note") or ""), str(r.get("content") or "")
                )
            )
            # 重要性 + 相关性叠起来会顶到 100%，留 10% 的「这次没想起来」
            p = min(0.9, p)
            if p <= 0 or random.random() >= p:
                continue
            try:
                await self.store.record_hit(
                    int(r["atom_id"]), next_at=self._next_review_for(r)
                )
            except Exception:
                pass
            note = str(r.get("note") or "").strip()
            tail = f"（{note}）" if note else ""
            raw_content = str(r.get("content") or "")[:120]
            content = injector_mod.normalize_text(
                raw_content,
                is_group=not event.is_private_chat(),
            )
            # 主人/别人的记忆保留名字，别把名字换成「你」；否则她会把「你」当成自己
            if self._activation_subject(r)[0] != "self":
                content = raw_content
            dnote = ""
            try:
                dnote = activation.date_note(
                    str(r.get("content") or ""),
                    float(r.get("said_at") or 0.0) or time.time(),
                    time.time(),
                )
            except Exception:
                dnote = ""
            async def _note() -> None:
                try:
                    await self.store.log_spark(
                        sid, int(r["atom_id"]), str(r.get("content") or "")
                    )
                except Exception:
                    pass

            # 先让她自己过一遍脑子：该不该提、怎么提
            subject_hint = self._subject_hint(r)
            raw_block = (
                "[你此刻突然想起]\n"
                f"{content}{dnote}{tail}\n"
                f"（{subject_hint} 别用第三人称说自己或主人。）\n"
                "想起就自然带一句，别硬提；不想提就略过，别解释为什么想起。"
            )
            if bool(self.conf.get("hot_think_enabled", True)):
                now_ts = time.time()
                last_think = float(getattr(self, "_last_think_ts", 0.0) or 0.0)
                cd = float(self.conf.get("hot_think_cooldown", 20) or 0)
                min_p = float(self.conf.get("hot_think_min_p", 0.5) or 0)
                if p < min_p or now_ts - last_think < cd:
                    # 概率不高 / 刚想过一次 → 别为了一条记忆再调一次模型
                    await _note()
                    return raw_block
                self._last_think_ts = now_ts
                thought = await self._think_before_say(
                    content=content + dnote + tail,
                    event=event,
                    subject_hint=subject_hint,
                )
                if thought is None:  # 思考失败 → 退回原样注入
                    await _note()
                    return raw_block
                if not thought:  # 想过了，决定不说
                    logger.debug(f"[human_like_mem] 想起了但决定不说: {content[:30]}")
                    return ""
                await _note()
                return (
                    "[你心里刚浮起一念]\n"
                    f"{thought}\n"
                    "（顺着眼前的话自然带出来，一句就够；别说这是你刚想起的。）"
                )
            await _note()
            return raw_block
        return ""

    async def _think_before_say(
        self, *, content: str, event: AstrMessageEvent, subject_hint: str = ""
    ) -> "str | None":
        """活化想起来之后，先让模型自己过一轮：要不要提、怎么提。

        返回要说的话；空串 = 决定不说；None = 这步挂了（调用方退回原样注入）。
        """
        bot_name = str(self.conf.get("bot_name") or "我").strip() or "我"
        try:
            who = event.get_sender_name() or "对方"
        except Exception:
            who = "对方"
        is_private = True
        try:
            is_private = bool(event.is_private_chat())
        except Exception:
            is_private = True
        scene = "私聊" if is_private else "群聊（好几个人在）"
        said = str(getattr(event, "message_str", "") or "")[:120]
        prompt = (
            f"现在是{scene}，{who}刚说了：{said or '（没说话/在群里刷着）'}\n"
            f"你心里忽然浮现出这件事：{content}\n\n"
            + (f"（{subject_hint}）\n" if subject_hint else "")
            + "先自己过一遍，别急着说：\n"
            + "1. 这件事跟眼前的话搭不搭？现在提会不会突兀？\n"
            + "2. 提出来是让他舒服，还是扫兴/催他/翻旧账？\n"
            + "3. 要提的话，一句话怎么说最自然？\n\n"
            + "（只照记忆里明确写了的事，别改谁对谁做了什么；拿不准就只输出 SKIP。）\n"
            + "只输出两种之一：\n"
            + "- 不想提，就只输出 SKIP\n"
            + "- 想提，就输出那一句话（不超过 30 字，你自己的口吻，别写「我想起」「我记得」）"
        )
        try:
            provider = self.context.get_using_provider()
            if provider is None:
                return None
            resp = await asyncio.wait_for(
                provider.text_chat(
                    prompt=prompt,
                    system_prompt=(
                        f"你是{bot_name}。你正跟人聊天，心里冒出一件旧事，"
                        "先想想该不该提，再决定说不说。"
                    ),
                    contexts=[],
                ),
                timeout=float(self.conf.get("hot_think_timeout", 12) or 12),
            )
            text = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as e:
            logger.debug(f"[human_like_mem] 活化思考失败，退回直接注入: {e!r}")
            return None
        if not text or self._is_skip_like(text):
            return ""
        # 去掉偶发的引号/前缀
        text = text.strip().strip("\"'“”「」")
        return text[:80]

    async def _silence_due_reviews(self, rows: list[dict]) -> int:
        """到期复习项只推进复习进度，不拿它们当主动消息素材。"""
        n = 0
        for r in rows or []:
            if not int(r.get("review") or 0):
                continue
            if self._review_not_due(r):
                continue
            try:
                await self.store.record_hit(
                    int(r["atom_id"]), next_at=self._next_review_for(r)
                )
                n += 1
            except Exception:
                pass
        return n

    async def _cold_sparks(self) -> None:
        """空闲时突然想起一条，可能主动发条消息。"""
        if self.store is None:
            return
        if not bool(self.conf.get("activation_enabled", True)):
            return
        if not bool(self.conf.get("cold_activation_enabled", True)):
            return
        cfg = self._activation_params()
        now = time.time()
        # 免打扰时段
        hour = time.localtime().tm_hour
        qs = int(self.conf.get("quiet_start_hour", 23) or 23)
        qe = int(self.conf.get("quiet_end_hour", 8) or 8)
        in_quiet = (hour >= qs or hour < qe) if qs > qe else (qs <= hour < qe)
        if in_quiet:
            return
        # 空闲门槛
        idle_min = float(self.conf.get("cold_idle_minutes", 60) or 60)
        if now - self._last_activity_ts < idle_min * 60:
            return
        # 两次主动消息间隔
        gap_h = float(self.conf.get("cold_min_gap_hours", 4) or 4)
        if now - self._last_proactive_ts < gap_h * 3600:
            return
        # 每日上限
        today = time.strftime("%Y-%m-%d")
        if self._last_proactive_day != today:
            self._last_proactive_day = today
            self._proactive_count = 0
        if self._proactive_count >= int(self.conf.get("cold_daily_cap", 3) or 3):
            return
        try:
            rows = await self.store.list_activations(
                kind="cold", limit=int(self.conf.get("cold_candidates", 200) or 200)
            )
        except Exception as e:
            logger.debug(f"[human_like_mem] 取冷活化失败: {e!r}")
            return
        review_proactive = bool(self.conf.get("review_proactive_enabled", False))
        if not review_proactive:
            silent = await self._silence_due_reviews(rows)
            if silent:
                logger.info(f"[human_like_mem] 静默复习了 {silent} 条到期记忆（不主动发消息）")
        w_spec = str(self.conf.get("cold_worth_weights") or "") or cold_mod.DEFAULT_WEIGHTS
        conflict_pen = float(self.conf.get("cold_conflict_penalty", 0.4) or 0.4)
        scored = []
        for r in rows:
            # 复习项默认只静默推进，不能当“突然想起”发给主人
            if int(r.get("review") or 0) and not review_proactive:
                continue
            # 冷活化主动消息只提她自己/主人的事；别人的八卦留给聊天里再想起
            if self._activation_subject(r)[0] not in ("self", "owner"):
                continue
            if self._review_not_due(r):
                continue
            imp = float(r.get("importance") or 0.5)
            cd = activation.cooldown_days(imp, cd_min=cfg["cd_min"], cd_max=cfg["cd_max"])
            hit_p = activation.hit_probability(
                float(r.get("spark") or 0.0),
                hit_count=int(r.get("hit_count") or 0),
                last_hit_at=float(r.get("last_hit_at") or 0.0),
                cd_days=cd,
            )
            if hit_p <= 0:
                continue
            info = cold_mod.worth(
                r,
                owner_id=str(self.owner_id or ""),
                weights=w_spec,
                conflict_penalty=conflict_pen,
            )
            factor = cold_mod.cold_factor(info["worth"], k=cfg["k_cold"])
            p = (
                hit_p
                * cfg["prob"]
                * cfg["cold_base"]
                * factor
                * activation.proximity_factor(
                    str(r.get("note") or ""), str(r.get("content") or "")
                )
            )
            p = min(1.0, p)
            if p > 0:
                scored.append((p, info, r))
        scored.sort(key=lambda x: (x[0], x[1]["worth"]), reverse=True)
        top = int(self.conf.get("cold_roll_top", 60) or 60)
        for p, info, r in scored[:top]:
            if random.random() >= p:
                continue
            logger.info(
                "[human_like_mem] 冷活化想起："
                f"{cold_mod.describe(info, str(r.get('content') or ''))}"
            )
            await self._proactive_think(r)
            return

    async def _proactive_think(self, act: dict) -> None:
        """突然想起一件事 → 让她想一下，愿意的话主动发一句。"""
        session = self._owner_private_session()
        if not session:
            logger.debug("[human_like_mem] 没有主人私聊 session，跳过主动消息")
            return
        raw_content = str(act.get("content") or "").strip()
        note = str(act.get("note") or "").strip()
        if not raw_content:
            return
        content = injector_mod.normalize_text(raw_content, is_group=False)
        # 主人/别人的记忆保留名字，别把名字换成「你」；否则她会把「你」当成自己
        if self._activation_subject(act)[0] != "self":
            content = raw_content
        try:
            dnote = activation.date_note(
                str(act.get("content") or ""),
                float(act.get("said_at") or 0.0) or time.time(),
                time.time(),
            )
        except Exception:
            dnote = ""
        subject_hint = self._subject_hint(act)
        prompt = (
            f"你此刻闲着，突然想起一件事：{content}{dnote}"
            + (f"（{note}）" if note else "")
            + f"\n（{subject_hint} 别用第三人称说自己或主人。"
            "日子已经过去就按过去说，别再说「快到了」；"
            "原文没说现在怎样，就不要替人编结果。想主动说时主语要分清，"
            "别把别人的事说成自己的。只照这条记忆里明确写了的事说，不要补充没写的；"
            "不要改谁对谁做了什么（比如「我欠你」不能说成「你欠我」，"
            "「我让你早睡」不能说成「我早睡了」）。拿不准就只回 SKIP，不要解释。）"
            + "\n\n要不要主动找主人说一句？自然点，像随口提起，不超过 40 个字；"
            "不想说就只回 SKIP。"
        )
        text = ""
        bot_name = str(self.conf.get("bot_name") or "我").strip() or "我"
        try:
            provider = self.context.get_using_provider()
            if provider is not None:
                resp = await provider.text_chat(
                    prompt=prompt,
                    system_prompt=f"你是{bot_name}。你突然想起一件事，决定要不要主动跟主人说。",
                    contexts=[],
                )
                text = str(getattr(resp, "completion_text", "") or "").strip()
        except Exception as e:
            logger.warning(f"[human_like_mem] 主动想起生成失败: {e!r}")
            return
        try:
            await self.store.record_hit(
                int(act["atom_id"]), next_at=self._next_review_for(act)
            )
        except Exception:
            pass
        if not text or self._is_skip_like(text) or len(text) > 120:
            logger.info(f"[human_like_mem] 想起但没开口: {content[:30]}")
            return
        try:
            await self.context.send_message(session, MessageChain().message(text))
            self._last_proactive_ts = time.time()
            self._proactive_count += 1
            logger.info(f"[human_like_mem] 主动想起并开口: {text[:40]}")
        except Exception as e:
            logger.warning(f"[human_like_mem] 主动消息发送失败: {e!r}")

    def _owner_private_session(self) -> str:
        """拿主人的私聊 session（配置优先，否则用最近一次主人私聊的）。"""
        fixed = str(self.conf.get("proactive_session", "") or "").strip()
        if fixed:
            return fixed
        return str(getattr(self, "_owner_session", "") or "")

    def _bot_display_name(self) -> str:
        """记录「谁改的」用的显示名，配置里没写就用中性词，不硬编码。"""
        return str(self.conf.get("bot_name") or "").strip() or "系统"

    async def _maybe_sleep(self) -> None:
        """到睡眠窗口、今晚没睡过 → 后台跑一次睡眠整理。"""
        if not bool(self.conf.get("sleep_enabled", True)):
            return
        if self.store is None:
            return
        if self._sleeping or (self._sleep_task and not self._sleep_task.done()):
            return
        if not self._in_sleep_window():
            return
        state = self._load_sleep_state()
        today = time.strftime("%Y-%m-%d", time.localtime())
        if state.get("date") == today:
            return
        self._sleeping = True
        self._wake_count = 0
        self._wake_window_start = time.time()
        self._sleep_task = asyncio.create_task(self._sleep_consolidate(today), name="lingguang-mem-sleep")

    async def _sleep_consolidate(self, today: str) -> None:
        """睡眠整理：近几日记忆按情绪强烈排序，强化 + 归因 +（可选）AI 微调。"""
        started = time.time()
        woke = False
        n_total = n_top = boosted = refined = 0
        self_attr = other_attr = 0
        try:
            atoms = await self.store.recent_created(
                days=float(self.conf.get("sleep_lookback_days", 3) or 3),
                limit=int(self.conf.get("sleep_lookback_limit", 500) or 500),
            )
            n_total = len(atoms)
            if atoms:
                atoms.sort(
                    key=lambda a: abs(float(a.valence or 0)) + float(a.arousal or 0),
                    reverse=True,
                )
                top = atoms[: int(self.conf.get("sleep_top_n", 50) or 50)]
                n_top = len(top)
                for a in top:
                    if not self._sleeping:
                        woke = True
                        break
                    attr = await self._attribution_for(a)
                    if attr == "self":
                        self_attr += 1
                    elif attr == "other":
                        other_attr += 1
                    extra = float(self.conf.get("sleep_boost", 0.1) or 0.1)
                    if attr == "self":
                        extra *= 1.2
                    elif attr == "other":
                        extra *= 0.5
                    if await self.store.boost_atom(a.atom_id, float(a.importance or 0) + extra, attr):
                        boosted += 1
            if not woke and self._sleeping and bool(self.conf.get("sleep_ai_refine", True)):
                refined = await self._ai_refine(atoms)
            # 睡眠重判：随机抽 10 条，重新安排置信度和标签（含情绪）
            if not woke and self._sleeping:
                await self._resleep_reclassify(
                    int(self.conf.get("sleep_reclassify_count", 10) or 10)
                )
        except Exception as e:
            logger.warning(f"[human_like_mem] 睡眠整理失败: {e!r}")
        finally:
            self._sleeping = False
            self._sleep_task = None
            self._write_sleep_log(started, n_total, n_top, boosted, refined, self_attr, other_attr, woke)
            state = self._load_sleep_state()
            state["date"] = today
            self._save_sleep_state(state)
        logger.info(
            f"[human_like_mem] 睡眠整理完：共 {n_total} 条，强化 {boosted} 条"
            f"（自责 {self_attr} / 评价降低 {other_attr}），AI 微调 {refined} 条，"
            f"被唤醒 {'是' if woke else '否'}"
        )

    async def _attribution_for(self, atom: Atom) -> str:
        """责怪归因：看 hlp 的好感（≥60 自责 self，≤40 评价降低 other）。"""
        if str(atom.nature or "") != "scold":
            return ""
        who = str(atom.who_name or atom.who_id or "").strip()
        if not who:
            return "ambiguous"
        aff = await self._read_affection(who)
        if aff >= 60:
            return "self"
        if aff <= 40:
            return "other"
        return "ambiguous"

    async def _read_affection(self, person_key: str) -> float:
        """读 hlp 评价体系里某人的好感。没读到返回 50（中性）。"""
        pdb = self._find_personality_db()
        if not pdb:
            return 50.0
        try:
            uri = f"file:{pdb.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT affection FROM person_ratings "
                    "WHERE person_key = ? OR name = ? ORDER BY updated_at DESC LIMIT 1",
                    (person_key, person_key),
                )
                row = await cur.fetchone()
            return float(row[0]) if row else 50.0
        except Exception:
            return 50.0

    async def _ai_refine(self, atoms: list[Atom]) -> int:
        """AI 微调：对情绪最强烈的几条，让模型判重要性/性质要不要改。"""
        if not atoms:
            return 0
        cands = [
            a for a in atoms[: int(self.conf.get("sleep_ai_refine_top", 8) or 8)]
            if str(a.nature or "") in ("scold", "praise", "emotion")
        ]
        if not cands:
            return 0
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return 0
        lines = "\n".join(
            f"{a.atom_id}|{a.nature}|{a.who_name or a.who_id}|{a.importance:.2f}|{str(a.content)[:60]}"
            for a in cands
        )
        try:
            resp = await provider.text_chat(
                prompt=(
                    "下面是几条记忆原子，格式：id|性质|谁说的|重要性|内容。\n"
                    f"{lines}\n\n"
                    "判断哪条的重要性该上调/下调（±0.2 内）、哪条性质判错了该改"
                    "（joke/scold/request/fact/question/emotion）。只改真正该改的，没把握别改。\n"
                    "输出 JSON：{\"fixes\":[{\"id\":123,\"importance_delta\":0.1,\"new_nature\":\"scold\"}]}"
                ),
                contexts=[],
            )
            raw = str(getattr(resp, "completion_text", "") or "").strip()
            obj = self._parse_json_obj(raw)
        except Exception as e:
            logger.debug(f"[human_like_mem] AI 微调失败: {e!r}")
            return 0
        fixes = obj.get("fixes") if isinstance(obj, dict) else []
        if not isinstance(fixes, list):
            return 0
        applied = 0
        for fx in fixes:
            if not isinstance(fx, dict):
                continue
            try:
                aid = int(fx.get("id"))
            except (TypeError, ValueError):
                continue
            atom = next((a for a in cands if a.atom_id == aid), None)
            if atom is None:
                continue
            try:
                delta = max(-0.2, min(0.2, float(fx.get("importance_delta") or 0)))
            except (TypeError, ValueError):
                delta = 0.0
            new_nature = str(fx.get("new_nature") or "").strip()
            if new_nature in ("joke", "scold", "request", "fact", "question", "emotion") and new_nature != atom.nature:
                await self.store.update_nature(aid, new_nature, reason="sleep_ai_refine", changed_by="llm")
            if abs(delta) > 0.001:
                await self.store.boost_atom(aid, float(atom.importance or 0) + delta, "")
            applied += 1
        return applied

    @staticmethod
    def _parse_json_obj(raw: str) -> dict:
        s = str(raw or "").strip()
        if "```" in s:
            for seg in s.split("```"):
                seg = seg.strip()
                if seg.startswith("json"):
                    seg = seg[4:].strip()
                if seg.startswith("{"):
                    s = seg
                    break
        i, j = s.find("{"), s.rfind("}")
        if i < 0 or j <= i:
            return {}
        try:
            obj = json.loads(s[i : j + 1])
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _write_sleep_log(self, started, n_total, n_top, boosted, refined, self_attr, other_attr, woke) -> None:
        try:
            path = os.path.join(self.data_dir, "sleep_log.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.time(),
                    "duration": round(time.time() - started, 1),
                    "total": n_total, "top": n_top, "boosted": boosted,
                    "refined": refined, "self_blame": self_attr, "other_lowered": other_attr,
                    "woke": woke,
                }, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.debug(f"[human_like_mem] 写睡眠日志失败: {e!r}")

    async def _index_missing_vectors(self, batch: int = 64) -> int:
        """给还没向量的原子补上（新记忆不会漏掉语义检索）。"""
        store = self.store
        if store is None or store.vector_index is None or store.embedding_client is None:
            return 0
        if not await store.embedding_client.available():
            return 0
        try:
            async with store._connect() as db:
                cursor = await db.execute(
                    "SELECT id, content FROM atoms WHERE status IN ('active','candidate') "
                    "ORDER BY id DESC LIMIT 500"
                )
                rows = await cursor.fetchall()
        except Exception as e:
            logger.debug(f"[human_like_mem] 取待建向量原子失败: {e!r}")
            return 0
        if not rows:
            return 0
        id_to_text = {int(r[0]): str(r[1] or "") for r in rows}
        missing = await store.vector_index.missing_ids(list(id_to_text.keys()), limit=batch)
        if not missing:
            return 0
        texts = [id_to_text[a] for a in missing]
        vecs = await store.embedding_client.embed_batch(texts)
        pairs = [(a, v) for a, v in zip(missing, vecs) if v is not None]
        if pairs:
            await store.vector_index.save_many(
                pairs, model=str(self.conf.get("semantic_model", "bge-m3"))
            )
            await store.vector_index.load(force=True)
            logger.info(f"[human_like_mem] 新记忆补向量 {len(pairs)} 条")
        return len(pairs)

    # ---------- 存消息 ----------

    @filter.event_message_type(filter.EventMessageType.ALL, priority=95)
    async def _capture(self, event: AstrMessageEvent):
        """把每条消息先存下来（不拦、不改）。"""
        self._note_wake(event)
        self._last_activity_ts = time.time()
        if self.conv is None:
            return
        try:
            session_id = str(event.unified_msg_origin or "")
            content = str(getattr(event, "message_str", "") or "").strip()
            if not session_id or not content:
                return
            # 记住主人的私聊 session，主动消息要用
            try:
                if (
                    "FriendMessage" in session_id
                    and str(event.get_sender_id() or "") == self.owner_id
                ):
                    self._owner_session = session_id
            except Exception:
                pass
            await self.conv.add_message(
                session_id,
                content,
                sender_id=str(event.get_sender_id() or ""),
                sender_name=str(event.get_sender_name() or ""),
                role="user",
                group_id=str(event.get_group_id() or ""),
                platform=str(event.get_platform_name() or ""),
                is_bot=False,
                create_time=time.time(),
                metadata={
                    "at_me": self._is_at_me(event),
                    "mentions_me": self._text_mentions_me(content),
                },
            )
            # 够了就总结
            threshold = int(self.conf.get("summary_trigger_messages", 30) or 30)
            n = await self.conv.count_unsummarized(session_id)
            if n >= threshold:
                asyncio.create_task(self._summarize_session(session_id))
        except Exception as e:
            logger.debug(f"[human_like_mem] 存消息失败: {e!r}")

    @filter.after_message_sent()
    async def _capture_self(self, event: AstrMessageEvent):
        """把她自己刚发出去的话也存下来，总结时就能记「她说过什么」。

        之前只收别人的消息，总结器里那句「你自己说过的话也要记」其实没有原文可用。
        """
        if self.conv is None:
            return
        if not bool(self.conf.get("capture_self", True)):
            return
        try:
            result = event.get_result()
            text = (result.get_plain_text() if result else "") or ""
            text = text.strip()
            session_id = str(event.unified_msg_origin or "")
            if not session_id or not text:
                return
            await self.conv.add_message(
                session_id,
                text,
                sender_id="",
                sender_name=str(self.conf.get("bot_name", "我") or "我"),
                role="self",
                group_id=str(event.get_group_id() or ""),
                platform=str(event.get_platform_name() or ""),
                is_bot=True,
                create_time=time.time(),
            )
            threshold = int(self.conf.get("summary_trigger_messages", 30) or 30)
            n = await self.conv.count_unsummarized(session_id)
            if n >= threshold:
                asyncio.create_task(self._summarize_session(session_id))
        except Exception as e:
            logger.debug(f"[human_like_mem] 存自己消息失败: {e!r}")

    # ---------- 总结 ----------

    async def _summarize_session(self, session_id: str) -> None:
        if not (self.conv and self.store and self.summarizer):
            return
        try:
            msgs = await self.conv.unsummarized(session_id, limit=200)
            if len(msgs) < 6:
                return
            is_group = "GroupMessage" in session_id
            persona = ""
            try:
                persona = str(self.context.get_config().get("default_personality") or "")
            except Exception:
                pass
            mem = await self.summarizer.summarize(
                msgs, session_id=session_id, persona_id=persona, is_group=is_group
            )
            if mem is None:
                return
            await self.store.add_memory(mem)
            atom_objs = await self._build_atoms_for(mem, msgs)
            if atom_objs:
                # 人格一票否决：踩底线的直接丢，别入库
                atom_objs = await self._apply_boundary_veto(atom_objs)
            if atom_objs:
                # 挂 person_id：一条事件可能同时牵扯好几个人
                await self._attach_person_ids(atom_objs, mem.participant_identities)
                await self.store.add_atoms(atom_objs)
                # 活化因子：给「揪着心」的那几条挂火花（记忆中自己冒出来）
                await self._seed_activations(atom_objs)
                # 定性/情绪拿不准的，排进模型兜底队列
                await self._queue_uncertain(atom_objs)
            await self.conv.mark_summarized(session_id, int(msgs[-1]["id"]))
            logger.info(
                f"[human_like_mem] {session_id} 总结完成: "
                f"记忆 #{mem.memory_id}, {len(atom_objs)} 个原子"
            )
        except Exception as e:
            logger.error(f"[human_like_mem] 总结会话失败: {e!r}", exc_info=True)

    async def _build_atoms_for(self, mem: Memory, msgs: list[dict]) -> list[Atom]:
        if self.store is None:
            return []
        # 主要发言人：非 bot 的第一个
        who_id, who_name = "", ""
        for m in msgs:
            if not m.get("is_bot") and m.get("sender_id"):
                who_id = str(m["sender_id"])
                who_name = str(m.get("sender_name") or "")
                break
        source = "group" if mem.is_group else "private"
        said_at = float(msgs[-1].get("create_time") or time.time()) if msgs else time.time()

        # 逐条事实归属说话人：总结器被要求写成「某某说…」这种第三人称，
        # 按 fact 开头的名字推断是谁说的，不再整段都算第一个人说的。
        name_map: dict[str, tuple[str, str]] = {}
        bot_id = ""
        bot_name = str(self.conf.get("bot_name") or "").strip() or "我"
        for ident in mem.participant_identities or []:
            sid = str(ident.get("sender_id") or "").strip()
            nm = str(ident.get("display_name") or "").strip()
            if sid and nm:
                name_map[nm] = (sid, nm)
            if ident.get("is_bot") and sid:
                bot_id = sid
                bot_name = nm or bot_name
        if self.owner_name and self.owner_id:
            name_map.setdefault(self.owner_name, (self.owner_id, self.owner_name))
        fact_who: dict[str, tuple[str, str]] = {}
        bot_name_set = set(self._bot_names()) | {bot_name}
        expanded_facts: list[str] = []
        for fact in mem.key_facts:
            # 一条事实里混了好几个人说的话 → 拆开，一人一条，
            # 免得整条都记成第一个说话人的（她就是因此把自己的话当成别人的）
            segs = classifier_mod.split_fact_speakers(
                fact, names=name_map, bot_names=bot_name_set
            )
            if len(segs) > 1:
                for spk, seg in segs:
                    expanded_facts.append(seg)
                    if not spk:
                        fact_who[seg] = infer_fact_speaker(
                            fact, name_map=name_map, default=(who_id, who_name),
                            bot_id=bot_id, bot_name=bot_name,
                        )
                    elif spk in name_map:
                        fact_who[seg] = name_map[spk]
                    elif spk == "我" or spk == bot_name:
                        fact_who[seg] = (bot_id, bot_name or "我")
                    else:
                        fact_who[seg] = infer_fact_speaker(
                            seg, name_map=name_map, default=(who_id, who_name),
                            bot_id=bot_id, bot_name=bot_name,
                        )
            else:
                expanded_facts.append(fact)
                fact_who[fact] = infer_fact_speaker(
                    fact, name_map=name_map, default=(who_id, who_name),
                    bot_id=bot_id, bot_name=bot_name,
                )
        if expanded_facts:
            mem.key_facts = expanded_facts

        # 上下文
        ctx = extract_context(
            [type("M", (), {"content": m.get("content"), "sender_name": m.get("sender_name")})()
             for m in msgs[-3:]],
            count=int(self.conf.get("context_messages", 2) or 2),
            max_chars=int(self.conf.get("context_max_chars", 100) or 100),
        )

        # 回溯比对
        history: list[dict] = []
        cfg = self._cfg()
        if cfg["backfill_enabled"] and who_id and mem.key_facts:
            try:
                history = await self.store.find_related_history(
                    who_id, str(mem.key_facts[0]), days=cfg["backfill_lookback_days"]
                )
            except Exception as e:
                logger.debug(f"[human_like_mem] 回溯失败: {e!r}")

        atoms = build_atoms(
            mem.key_facts,
            memory_id=mem.memory_id,
            owner_id=self.owner_id,
            owner_name=self.owner_name,
            who_id=who_id,
            who_name=who_name,
            source=source,
            said_at=said_at,
            context=ctx,
            identities=mem.participant_identities,
            history=history,
            importance=mem.importance,
            session_id=mem.session_id,
            persona_id=mem.persona_id,
            topic=",".join(mem.topics[:1]),
            fact_who=fact_who,
            bot_names=[bot_name],
            owner_private=bool(
                source == "private" and self.owner_id and who_id == str(self.owner_id)
            ),
        )
        # 相关性：这句话是不是对我说的 / 和我有没有关系
        try:
            rel = await self._detect_relevance(msgs)
        except Exception:
            rel = "unrelated"
        for a in atoms:
            md = dict(a.metadata or {})
            # 逐条修正：别的对别人说的话，绝不可能算「对我说」
            # （批里有人 @ 过她时，整批会被判 direct，这是之前误判的根源）
            layer = str(getattr(a, "layer", "") or "")
            txt = str(getattr(a, "content", "") or "")
            if layer == "other_to_other":
                md["relevance"] = "mention" if self._text_mentions_me(txt) else "about"
            else:
                md["relevance"] = rel
            a.metadata = md
        return atoms

    async def _attach_person_ids(self, atoms: list[Atom], identities: list[dict]) -> None:
        """给每条原子挂上人库里的 person_id（不写名字，只写 id）。"""
        if not atoms or self.people is None:
            return
        # 先把这条记忆涉及的人都认一遍：QQ 优先，昵称其次
        cache: dict[tuple[str, str], str] = {}

        async def pid_for(qq: str, name: str) -> str:
            key = (qq, name)
            if key in cache:
                return cache[key]
            try:
                pid = await self.people.resolve(
                    qq=qq, name=name, create_if_missing=True, source="inferred"
                )
            except Exception as e:
                logger.debug(f"[human_like_mem] 认人失败: {e!r}")
                pid = ""
            cache[key] = pid
            return pid

        # 记忆级参与者（一条事件可能牵扯好几个人）
        ident_map: dict[str, str] = {}
        for ident in identities or []:
            if not isinstance(ident, dict):
                continue
            sid = str(ident.get("sender_id") or "").strip()
            dname = str(ident.get("display_name") or "").strip()
            if not sid and not dname:
                continue
            pid = await pid_for(sid, dname)
            if pid:
                for nm in (dname, *(ident.get("aliases") or [])):
                    nm = str(nm or "").strip()
                    if nm:
                        ident_map[nm] = pid
                ident_map[sid] = pid

        for atom in atoms:
            ids: list[str] = []
            if atom.who_id or atom.who_name:
                pid = await pid_for(atom.who_id, atom.who_name)
                if pid:
                    ids.append(pid)
            # 正文里提到的人也算「在场」
            for name, pid in ident_map.items():
                if not name or len(name) < 2:
                    continue
                if name in atom.content and pid not in ids:
                    ids.append(pid)
            atom.person_ids = ids

    # ---------- 黑话 + 短期线索 ----------

    def _slang_path(self) -> str:
        return os.path.join(self.data_dir, "slang.json")

    def _load_slang(self, group_id: str, limit: int = 12) -> list[str]:
        """读这个群自己的黑话。A 群的黑话喂给 B 群，模型只会乱用。"""
        p = self._slang_path()
        if not os.path.isfile(p) or not group_id:
            return []
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return []
        groups = data.get("groups") or {}
        items = groups.get(str(group_id)) or []
        return [str(x.get("word") or "") for x in items if x.get("word")][:limit]

    @staticmethod
    def _group_id_from(umo: str) -> str:
        """从 `平台:GroupMessage:群号` 里取群号。"""
        parts = str(umo or "").split(":")
        for seg in reversed(parts):
            if seg.isdigit() and len(seg) >= 5:
                return seg
        return ""

    async def _cue_block(self, umo: str) -> str:
        """刚才没说完的话——只在还没凉的时候提。"""
        if self.cues is None:
            return ""
        try:
            cues = await self.cues.active(umo, limit=3)
        except Exception:
            return ""
        if not cues:
            return ""
        from .core.cues import format_cues

        return format_cues(cues)

    # ---------- 注入 ----------

    # ---------- 检索路由：什么时候该补关系 ----------

    _REL_HARD_WORDS = ("谁", "关系", "还算不算", "他现在是什么", "是什么关系", "什么人")

    async def _maybe_relations(self, query: str, atoms: list[Atom]) -> str:
        """按定的六条规则决定要不要查关系库，要查就顺手补上。

        规则：
          ① 问题里有「谁/关系/还算不算/他现在是什么」→ 硬规则，直接查
          ② 同一个 person_id 出现 ≥2 次，且这些人最近 7 天有变动 → 查
          ③ 事件结果全在同一话题、没有任何人际线索 → 查（防着"看起来够了"）
          反向：事件结果里已经写明关系 → 跳过
        """
        if self.people is None or not atoms:
            return ""
        import re as _re

        q = str(query or "")
        reasons: list[str] = []

        # 反向：正文里已经出现「是…的…」这种关系描述，就不用再查
        if _re.search(r"是.{1,6}的(主人|朋友|家人|恋人|同事|同学|师父|徒弟)", " ".join(a.content for a in atoms)):
            return ""

        # ① 硬规则
        if any(w in q for w in self._REL_HARD_WORDS):
            reasons.append("问题里问了关系")

        # 收集涉及的人
        person_ids: list[str] = []
        for a in atoms:
            for pid in (a.person_ids or []):
                if pid and pid not in person_ids:
                    person_ids.append(pid)
        if not person_ids:
            return ""

        # ② 同一个人出现多次 + 最近有变动
        if not reasons:
            from collections import Counter
            cnt = Counter(pid for a in atoms for pid in (a.person_ids or []))
            hot = [pid for pid, n in cnt.items() if n >= 2]
            if hot:
                week_ago = time.time() - 7 * 86400
                try:
                    for pid in hot[:3]:
                        rels = await self.people.relations_of(pid)
                        if any(float(r.get("updated_at") or 0) >= week_ago for r in rels):
                            reasons.append("同一个人反复出现，且最近关系有变动")
                            break
                except Exception:
                    pass

        # ③ 全在同一话题、没人际线索
        if not reasons:
            topics = {a.topic for a in atoms if a.topic}
            if len(topics) <= 1 and not any(a.layer in ("owner_to_other", "me_to_other", "other_to_other") for a in atoms):
                reasons.append("结果全在同一话题，补一下人际线索")

        if not reasons:
            return ""

        # 查这些人现在的关系
        lines: list[str] = []
        for pid in person_ids[:4]:
            try:
                card = await self.people.describe(pid)
            except Exception:
                continue
            if not card.get("relations"):
                continue
            name = ""
            for t in card.get("tags") or []:
                if t.get("kind") in ("nickname", "real_name") and t.get("value"):
                    name = str(t["value"])
                    break
            name = name or pid
            for r in card["relations"][:3]:
                other = r["b_id"] if r["a_id"] == pid else r["a_id"]
                guess = "（我猜的）" if r.get("source") == "inferred" else ""
                lines.append(f"- {name} 跟 {other} 是{r.get('rel_type')}{guess}")
        if not lines:
            return ""
        logger.debug(f"[human_like_mem] 补关系（{reasons[0]}）")
        return "[你记得的人际关系]\n" + "\n".join(lines[:6])
    # ---------- 底色：对话后判断感受变了吗 ----------

    @filter.on_llm_response()
    async def _attach_spark_said(self, event: AstrMessageEvent, response) -> None:
        """她刚回了话：如果这一轮注入过「突然想起」，把这句话挂上去。"""
        try:
            if self.store is None:
                return
            said = str(getattr(response, "completion_text", "") or "").strip()
            if not said:
                return
            sid = str(getattr(event, "unified_msg_origin", "") or "")
            await self.store.attach_spark_said(sid, said)
        except Exception as e:
            logger.debug(f"[human_like_mem] 记活化回话失败: {e!r}")

    @filter.on_llm_response()
    async def _tone_after_reply(self, event: AstrMessageEvent, response) -> None:
        """每轮回复后，后台判断这轮有没有改变她对说话人的感受。

        不阻塞回复：扔到后台任务里跑。
        """
        try:
            asyncio.create_task(self._judge_tone(event, response))
        except Exception:
            pass

    async def _judge_tone(self, event: AstrMessageEvent, response) -> None:
        if self.people is None:
            return
        try:
            cooldown = float(self.conf.get("tone_check_cooldown", 1800) or 1800)
            session = str(event.unified_msg_origin or "")
            now = time.time()
            if now - self._tone_checked.get(session, 0.0) < cooldown:
                return
            self._tone_checked[session] = now

            who_id = str(event.get_sender_id() or "").strip()
            who_name = str(event.get_sender_name() or "").strip()
            if not who_name:
                return
            # 忽略命令和空消息
            user_text = str(event.message_str or "").strip()
            if not user_text or len(user_text) < 4:
                return
            if user_text.startswith(("/", "!", "#")):
                return

            reply = str(getattr(response, "completion_text", "") or "").strip()
            if not reply:
                return

            from .core.people import ME_ID

            pid = await self.people.resolve(
                qq=who_id, name=who_name, create_if_missing=True
            )
            if not pid or pid == ME_ID:
                return

            current = await self.people.tone_of(ME_ID, pid)
            prompt = (
                f"你刚跟「{who_name}」聊了几句。\n"
                f"他说：{user_text[:200]}\n"
                f"你回：{reply[:200]}\n"
                f"你现在对他的感受是：{current or '（还没想过）'}\n\n"
                "这轮对话有没有让你对他的感受真的变了？"
                "只有确实变了才改——一次被夸/被骂不算，"
                "得是让你对他这个人有新的认识。\n"
                "用 JSON 回答，不要别的：\n"
                '{"changed": true/false, "tone": "新的感受一句话40字内第一人称写具体不空泛", "reason": "为什么变"}'
            )
            provider = self.context.get_using_provider()
            if provider is None:
                return
            resp = await provider.text_chat(prompt=prompt, contexts=[])
            raw = str(getattr(resp, "completion_text", "") or "").strip()
            if "```" in raw:
                for seg in raw.split("```"):
                    seg = seg.strip()
                    if seg.startswith("json"):
                        seg = seg[4:].strip()
                    if seg.startswith("{"):
                        raw = seg
                        break
            i, j = raw.find("{"), raw.rfind("}")
            if i < 0 or j <= i:
                return
            obj = json.loads(raw[i : j + 1])
            if not obj.get("changed"):
                return
            new_tone = str(obj.get("tone") or "").strip()[:80]
            if not new_tone:
                return
            res = await self.people.set_tone(
                ME_ID, pid, new_tone,
                reason=str(obj.get("reason") or "")[:150],
                changed_by=self._bot_display_name(),
            )
            if res.get("changed"):
                logger.info(
                    f"[human_like_mem] 底色更新 {who_name}：{new_tone[:36]}"
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"[human_like_mem] 判断底色失败: {e!r}")

    async def _read_boundaries(self) -> list[str]:
        """读人格核心层的底线清单。

        人格层里那句：『你教我的那些底线，还有我怕的东西，得能拦下不该记的。
        不能别人喂一句什么，就都照收。』
        """
        pdb = self._find_personality_db()
        if not pdb:
            return []
        try:
            uri = f"file:{pdb.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT core FROM personality_snapshots "
                    "ORDER BY version DESC, id DESC LIMIT 1"
                )
                row = await cur.fetchone()
        except Exception as e:
            logger.debug(f"[human_like_mem] 读底线失败: {e!r}")
            return []
        if not row:
            return []
        try:
            core = json.loads(row[0] or "{}")
        except Exception:
            return []
        if not isinstance(core, dict):
            return []
        return [
            str(x).strip()
            for x in (core.get("boundaries") or [])
            if str(x).strip()
        ]

    def _violates_boundary(self, atom: Atom, boundaries: list[str]) -> str:
        """判这条原子有没有踩底线。返回命中的底线（空串=没踩）。

        底线的写法是自然语言（"不记别人的隐私"），没法直接拿来做字符串匹配。
        所以分两层：
        1. 硬规则：把常见的几条底线翻译成对 atom 字段的判断
        2. 关键词：底线里出现某个词，就检查内容里有没有对应的信号
        """
        joined = " ".join(boundaries)
        content = str(getattr(atom, "content", "") or "")
        privacy = str(getattr(atom, "privacy", "") or "")
        mtype = str(getattr(atom, "mtype", "") or "")
        nature = str(getattr(atom, "nature", "") or "")
        layer = str(getattr(atom, "layer", "") or "")
        who_id = str(getattr(atom, "who_id", "") or "")

        # 硬规则一：隐私
        if ("隐私" in joined or "秘密" in joined) and privacy == "sensitive":
            return "不记别人的隐私/秘密"

        # 硬规则二：不替主人答应事
        if ("替主人" in joined or "代主人" in joined or "替人答应" in joined):
            if mtype == "promise" and who_id and who_id != self.owner_id:
                return "不替主人答应没把握的事"

        # 硬规则三：不为了讨好去夸
        if "讨好" in joined:
            if nature == "praise" and layer in ("me_to_other", "me_to_owner"):
                return "不学别人说话来讨好"

        # 关键词兜底：底线里提到的词，内容里也出现，就降级
        # 只取 3-6 字的中文片段，太短会误伤
        for b in boundaries:
            for seg in re.findall(r"[\u4e00-\u9fa5]{3,6}", str(b)):
                if seg in content and seg not in ("不记别人", "不替主人", "不学别人"):
                    return b
        return ""

    async def _apply_boundary_veto(self, atoms: list[Atom]) -> list[Atom]:
        """人格一票否决：踩底线的记忆不入库。

        注意：是**丢掉**，不是标记。人格层说的是「拦下不该记的」——
        留一条"被否决过"的记录在库里，等于没拦住。
        """
        boundaries = await self._read_boundaries()
        if not boundaries or not atoms:
            return atoms
        kept: list[Atom] = []
        for a in atoms:
            hit = self._violates_boundary(a, boundaries)
            if hit:
                logger.info(
                    f"[human_like_mem] 底线拦截（{hit}）：{str(a.content)[:40]}"
                )
                continue
            kept.append(a)
        return kept

    # ---------- 价值驱动检索（读人格） ----------

    def _find_personality_db(self) -> str | None:
        """人格插件的库。没装也不影响，只是不做加权。

        路径自动探测：从自己的 data 目录推同级目录，不写死盘符。
        """
        try:
            base = os.path.dirname(self.data_dir)
            p = os.path.join(
                base, "Humanlike_Personality", "personality.db"
            )
            if os.path.isfile(p):
                return p
        except Exception:
            pass
        # 兜底：从插件代码目录往上找 data/plugin_data
        try:
            here = os.path.abspath(__file__)
            for _ in range(6):
                here = os.path.dirname(here)
                p = os.path.join(
                    here, "data", "plugin_data",
                    "Humanlike_Personality", "personality.db",
                )
                if os.path.isfile(p):
                    return p
        except Exception:
            pass
        return None

    async def _read_focus(self, limit: int = 30) -> list[tuple[str, float]]:
        """读人格里的「恐惧自我 + 价值观」，当作检索的关注点。

        返回 (词, 权重) 列表。为什么带权重：
        - 完整片段（"变笨变呆"）语义准，权重 1.0
        - 2-gram（"变笨"/"变呆"）命中率高但噪声大（"的工"会命中"工具链"），权重压到 0.4

        这叫价值驱动的检索（value-directed retrieval）——
        人的记忆不是按热度排的，是按在乎程度排的。
        """
        pdb = self._find_personality_db()
        if not pdb:
            return []
        try:
            uri = f"file:{pdb.replace(os.sep, '/')}?mode=ro"
            async with aiosqlite.connect(uri, uri=True) as db:
                cur = await db.execute(
                    "SELECT adaptations FROM personality_snapshots "
                    "ORDER BY version DESC, id DESC LIMIT 1"
                )
                row = await cur.fetchone()
        except Exception as e:
            logger.debug(f"[human_like_mem] 读人格失败: {e!r}")
            return []
        if not row:
            return []
        try:
            ad = json.loads(row[0] or "{}")
        except Exception:
            return []
        if not isinstance(ad, dict):
            return []
        out: list[str] = []
        ps = ad.get("possible_selves") or {}
        if isinstance(ps, dict):
            out.extend(str(x) for x in (ps.get("feared") or []))
        out.extend(str(x) for x in (ad.get("values") or []))

        STOP_GRAMS = {
            "的话", "之后", "一直", "什么", "这个", "那个", "就是", "他们",
            "我们", "你们", "自己", "以及", "而且", "但是", "因为", "所以",
            "的时", "时候", "不是", "没有", "可以", "应该", "还是", "已经",
            "工具", "记忆", "代码", "插件", "说话", "样子", "存在", "事情",
            "东西", "问题", "地方", "一个", "怎么", "现在", "这里", "那里",
            "开始", "结束", "起来", "出来", "下去",
        }
        seen: dict[str, float] = {}

        def add(term: str, weight: float) -> None:
            t = term.strip()
            if not t or not re.search(r"[\u4e00-\u9fa5a-zA-Z]", t):
                return
            if seen.get(t, 0) < weight:
                seen[t] = weight

        for x in out:
            for seg in re.split(r"[，、。；,;：:！!？?…—\s]+", str(x)):
                s = seg.strip()
                if 2 <= len(s) <= 12:
                    add(s, 1.0)          # 完整片段权重最高
                if len(s) >= 3:
                    for i in range(len(s) - 1):
                        gram = s[i : i + 2]
                        if gram in STOP_GRAMS:
                            continue
                        add(gram, 0.2)   # 2-gram 只做微调，权重压得很低
        items = sorted(seen.items(), key=lambda kv: -kv[1])[:limit]
        return items

    async def _apply_focus(self, atoms: list[Atom]) -> list[Atom]:
        """按关注点重排：命中的往前，但重要度高的不会被埋没。"""
        focus = await self._read_focus()
        if not focus or not atoms:
            return atoms
        try:
            def _score(a: Atom) -> float:
                c = str(getattr(a, "content", "") or "")
                # 取命中的最高权重，不累加——累加会让一堆 2-gram 把无关记忆顶上去
                best = 0.0
                for kw, w in focus:
                    if kw and kw in c and w > best:
                        best = w
                imp = float(getattr(a, "importance", 0) or 0)
                # 完整命中 +0.35（能翻过 0.3 的重要度差），2-gram 只 +0.07（只在同档内微调）
                return best * 0.35 + imp

            return sorted(atoms, key=_score, reverse=True)
        except Exception as e:
            logger.debug(f"[human_like_mem] 关注点重排失败: {e!r}")
            return atoms

    # ---------- 注入 ----------

    @filter.on_llm_request()
    def _format_knowledge(self, rows: list[dict]) -> str:
        """知识块：短、可读、不占太多字数。"""
        if not rows:
            return ""
        try:
            max_chars = int(self.conf.get("knowledge_inject_chars", 200) or 200)
        except (TypeError, ValueError):
            max_chars = 200
        label = {"subject": "学科", "person": "某人", "common": "常识", "skill": "技能", "self": "经历"}
        lines: list[str] = []
        used = 0
        for r in rows:
            text = str(r.get("content") or "").strip()
            if not text:
                continue
            tag = label.get(str(r.get("category") or ""), "")
            subject = str(r.get("subject") or "").strip()
            is_person = str(r.get("category") or "") == "person"
            head = f"{subject}·" if (is_person and subject and not text.startswith(subject)) else ""
            line = f"- {head}{text}" + (f"（{tag}）" if tag and not head else "")
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ""
        return (
            "[你知道的]\n" + "\n".join(lines)
            + "\n（这些是你学到的；用得上就自然用，别说「我学过」「资料上说」）"
        )

    def _format_person_cards(self, cards: list[dict]) -> str:
        """人物卡块：这个人怎么称呼、什么身份、什么习惯。"""
        if not cards:
            return ""
        try:
            max_chars = int(self.conf.get("person_cards_inject_chars", 120) or 120)
        except (TypeError, ValueError):
            max_chars = 120
        label = {"爱称": "爱称", "外号": "外号", "别称": "别称", "简称": "简称"}
        lines: list[str] = []
        used = 0
        for c in cards:
            name = str(c.get("name") or c.get("person_key") or "").strip()
            if not name:
                continue
            bits = [name]
            aliases = c.get("aliases") or []
            if aliases:
                shown = "、".join(
                    str(a.get("text") or "") for a in aliases[:4] if a.get("text")
                )
                if shown:
                    bits.append(f"叫：{shown}")
            relation = str(c.get("relation") or "").strip()
            if relation:
                bits.append(relation)
            habits = c.get("habits") or {}
            if isinstance(habits, dict) and habits:
                h = "；".join(
                    f"{k}：{str(v)[:30]}" for k, v in list(habits.items())[:2]
                )
                if h:
                    bits.append(h)
            line = "- " + "｜".join(bits)
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ""
        return (
            "[关于这些人]\n" + "\n".join(lines)
            + "\n（这是你对他的称呼和了解；喊法按你平时的习惯来，别叫错）"
        )

    def _format_unknowns(self, rows: list[dict]) -> str:
        """「我拿不准的」：被反复问到但还没学会的东西。"""
        if not rows:
            return ""
        lines: list[str] = []
        for r in rows[:4]:
            topic = str(r.get("topic") or "").strip()
            if not topic:
                continue
            n = int(r.get("asked_count") or 0)
            lines.append(f"- {topic}（被问过 {n} 次，我还没学会）")
        if not lines:
            return ""
        return (
            "[我拿不准的]\n" + "\n".join(lines)
            + "\n（不知道就说不知道；有印象但没把握就说大概；别编。)"
        )

    def _add_block(self, text: str, block: str, *, prepend: bool = False) -> str:
        """按总预算拼注入块：预算不够时，低优先级的整块丢掉。"""
        if not block:
            return text
        try:
            total = int(self.conf.get("inject_total_chars", 2200) or 0)
        except (TypeError, ValueError):
            total = 0
        if total > 0 and len(text) + len(block) + 1 > total:
            logger.debug(f"[human_like_mem] 注入预算满了，跳过一块（{len(block)} 字）")
            return text
        if prepend:
            return (block + "\n" + text) if text else block
        return (text + "\n" + block) if text else block

    async def _inject(self, event: AstrMessageEvent, req: ProviderRequest):
        if self.store is None or self.injector is None:
            return
        if not bool(self.conf.get("inject_enabled", True)):
            return
        # 共享受限参数 60 秒刷一次（别家插件可能刚改过）
        if time.time() - self._params_ts > 60:
            try:
                await self._refresh_params()
            except Exception:
                pass
        try:
            is_group = "GroupMessage" in str(event.unified_msg_origin or "")
            query = str(getattr(event, "message_str", "") or "").strip()
            # 相关性门槛：私聊 / @我 / 提我名 → 全量；否则话题检索照跑
            # （提到一件事就该过一遍回忆，检索不到自然为空、只剩热记忆）
            rel = self._fast_relevance(event, query)
            is_full = (not is_group) or rel in ("direct", "mention")
            hot_n = (
                int(self._eff("hot_memory_count", 3) or 3)
                if is_full
                else int(self.conf.get("unrelated_hot_count", 2) or 2)
            )
            cold_n = int(self._eff("recall_top_k", 8) or 8)

            # 注入游标：上几轮贴过的别再贴，冷却期内的也跳过
            session_key = str(event.unified_msg_origin or "")
            dedup_on = bool(self.conf.get("inject_dedup_enabled", True))
            exclude: set[int] = set()
            if dedup_on:
                try:
                    exclude = set(await self.store.load_inject_cursor(session_key))
                    exclude |= await self.store.recent_injected_ids(
                        session_key,
                        float(self.conf.get("inject_cooldown_hours", 6) or 6),
                    )
                except Exception as e:
                    logger.debug(f"[human_like_mem] 读注入游标失败: {e!r}")

            # 三层回想：热 + 冷（长期库 + 暂存区，search_atoms 已含 candidate）
            hot = await self.store.hot_atoms(query=query, hours=48, limit=hot_n)
            cold = (
                await self.store.search_atoms(query, limit=cold_n)
                if query and cold_n
                else []
            )
            if exclude:
                hot_f = [a for a in hot if a.atom_id not in exclude]
                cold_f = [a for a in cold if a.atom_id not in exclude]
                # 全被冷却掉了就别硬空着：这一轮放开限制，不然她会"失忆"
                if hot_f or cold_f:
                    hot, cold = hot_f, cold_f
            merged: list[Atom] = []
            seen: set[int] = set()
            for a in (hot + cold):
                if a.atom_id in seen:
                    continue
                seen.add(a.atom_id)
                merged.append(a)
            # 人相关优先：聊到谁，关于谁的先冒
            mentioned = await self._mentioned_people_ids(query)
            if mentioned:
                merged = self._rank_by_people(merged, mentioned)
            # promotion：高相关（人相关/高重要）的长期记忆刷 last_access，提进热区
            if merged:
                await self._promote_recalled(merged, mentioned)
            # 价值驱动重排：按「她怕什么、在意什么」把相关的往前挪
            merged = await self._apply_focus(merged)
            tones = []
            try:
                if self.people is not None:
                    tones = await self.people.tones_of_me(limit=12)
            except Exception as e:
                logger.debug(f"[human_like_mem] 取底色失败: {e!r}")
            text = self.injector.build(
                merged,
                is_group=is_group,
                owner_id=self.owner_id,
                max_chars=int(self._eff("inject_max_chars", 1500) or 1500),
                tones=tones,
                total_atoms=await self._total_atoms_cached(),
            )
            # 活化自省：上一条如果是「突然想起」引出来的，让她知道那是自己的记忆
            try:
                note = await self.store.latest_spark_note(session_key)
                if note:
                    said = str(note.get("said") or "")
                    mem = str(note.get("memory") or "")
                    if activation.spark_related(said, mem):
                        nblock = activation.spark_note_text(said, mem)
                        if nblock:
                            text = self._add_block(text, nblock)
                    await self.store.mark_spark_noted(int(note.get("id") or 0))
            except Exception as e:
                logger.debug(f"[human_like_mem] 活化自省注入失败: {e!r}")
            # 统一的「我」：跟人格/学习插件用同一份自我模型
            if bool(self.conf.get("self_inject_enabled", True)):
                try:
                    from .core import self_model as self_mod

                    me = await self_mod.read_self(self.data_dir)
                    head = self_mod.header(me, suffix="下面是我记得的事：")
                    if head:
                        text = self._add_block(text, head, prepend=True)
                except Exception as e:
                    logger.debug(f"[human_like_mem] 自我模型注入失败: {e!r}")
            # 记下这一轮真贴了哪几条：下一轮别再贴同样的
            if dedup_on:
                rendered = [
                    int(x)
                    for x in (getattr(self.injector, "last_rendered_ids", None) or [])
                    if x
                ]
                if rendered:
                    try:
                        await self.store.mark_injected(rendered)
                        await self.store.save_inject_cursor(
                            session_key,
                            rendered,
                            keep=int(self.conf.get("inject_cursor_size", 20) or 20),
                        )
                    except Exception as e:
                        logger.debug(f"[human_like_mem] 写注入游标失败: {e!r}")
            # 按六条规则决定要不要补人际关系
            try:
                rel_text = await self._maybe_relations(query, merged)
            except Exception as e:
                logger.debug(f"[human_like_mem] 补关系失败: {e!r}")
                rel_text = ""
            if rel_text:
                text = self._add_block(text, rel_text)
            # 黑话：这个群自己造的词
            try:
                gid = self._group_id_from(str(event.unified_msg_origin or ""))
                slang = self._load_slang(gid)
                if slang:
                    slang_block = (
                        "[这个群自己的叫法]"
                        + "、".join(slang[:10])
                        + "\n（知道就行，别硬套；不懂的时候别装懂）"
                    )
                    text = self._add_block(text, slang_block)
            except Exception as e:
                logger.debug(f"[human_like_mem] 黑话注入失败: {e!r}")
            # 短期线索：刚才没说完的话
            try:
                cue_text = await self._cue_block(str(event.unified_msg_origin or ""))
                if cue_text:
                    text = self._add_block(text, cue_text)
            except Exception as e:
                logger.debug(f"[human_like_mem] 线索注入失败: {e!r}")
            # 活化因子：聊天中突然想起一件事
            try:
                spark_text = await self._hot_spark(event)
                if spark_text:
                    text = self._add_block(text, spark_text)
            except Exception as e:
                logger.debug(f"[human_like_mem] 热活化失败: {e!r}")
            # 知识库：学科常识 / 某个人的习惯性格（跟事件记忆分开）
            try:
                if bool(self.conf.get("knowledge_enabled", True)):
                    krows = await self.store.search_knowledge(
                        query, limit=int(self.conf.get("knowledge_inject_count", 2) or 2) + 2
                    )
                    # 人物型知识统一并进人物卡：注入只走人物卡，避免两处口径打架
                    person_rows = [
                        r for r in krows if str(r.get("category") or "") == "person"
                    ]
                    krows = [
                        r for r in krows if str(r.get("category") or "") != "person"
                    ]
                    for pr in person_rows:
                        try:
                            await self.store.append_person_note(
                                str(pr.get("subject") or ""),
                                str(pr.get("content") or ""),
                                source="knowledge",
                            )
                        except Exception as e:
                            logger.debug(f"[human_like_mem] 知识并人物卡失败: {e!r}")
                    krows = krows[: int(self.conf.get("knowledge_inject_count", 2) or 2)]
                    kblock = self._format_knowledge(krows)
                    if kblock:
                        text = self._add_block(text, kblock)
                        kids = [int(r["id"]) for r in krows if r.get("id")]
                        await self.store.touch_knowledge(kids)
                        # 这条知识又在聊天里冒出来了 → 频率 +1
                        await self.store.bump_knowledge_mention(kids)
            except Exception as e:
                logger.debug(f"[human_like_mem] 知识注入失败: {e!r}")
            # 人物卡：提到谁就把「怎么称呼他 / 什么身份 / 什么习惯」带上
            try:
                if bool(self.conf.get("person_cards_enabled", True)):
                    cards = await self.store.match_person_cards(query, limit=2)
                    pblock = self._format_person_cards(cards)
                    if pblock:
                        text = self._add_block(text, pblock)
            except Exception as e:
                logger.debug(f"[human_like_mem] 人物卡注入失败: {e!r}")
            # 我拿不准的：被反复问过但还没学会的
            try:
                if bool(self.conf.get("unknown_enabled", True)):
                    urows = await self.store.list_unknowns(
                        limit=max(1, int(self.conf.get("unknown_inject_count", 2) or 2) * 3)
                    )
                    urows = [r for r in urows if int(r.get("asked_count") or 0) >= 2]
                    ublock = self._format_unknowns(urows[: int(self.conf.get("unknown_inject_count", 2) or 2)])
                    if ublock:
                        text = self._add_block(text, ublock)
            except Exception as e:
                logger.debug(f"[human_like_mem] 拿不准注入失败: {e!r}")
            # 工具自识：让她知道自己手上有哪些工具
            try:
                if bool(self.conf.get("tools_inject_enabled", True)):
                    tline = self._tools_line()
                    if tline:
                        text = self._add_block(text, tline)
            except Exception as e:
                logger.debug(f"[human_like_mem] 工具自识注入失败: {e!r}")
            # 精准边界：问句才自检，把握不高才提醒（放最后，临近回答）
            try:
                judge_on = bool(self.conf.get("judge_enabled", True))
                only_q = bool(self.conf.get("judge_only_questions", True))
                if judge_on and query and (not only_q or selfcheck.looks_like_question(query)):
                    judge = await self._judge_knowledge(query)
                    boundary = self._format_boundary(judge) if judge else ""
                    if boundary:
                        text = self._add_block(text, boundary)
            except Exception as e:
                logger.debug(f"[human_like_mem] 边界提醒失败: {e!r}")
            if text:
                # TextPart 在 astrbot.core.agent.message，不在 core.message.components
                from astrbot.core.agent.message import TextPart

                req.extra_user_content_parts.append(
                    TextPart(text=text).mark_as_temp()
                )
                logger.debug(f"[human_like_mem] 注入 {len(merged)} 条记忆")
        except Exception as e:
            logger.warning(f"[human_like_mem] 注入失败: {e!r}")

    # ---------- 问主人 ----------

    async def _ask_owner(self) -> None:
        if self.store is None:
            return
        cooldown = float(self.conf.get("ask_cooldown_minutes", 10) or 10) * 60
        if time.time() - self._last_ask < cooldown:
            return
        atoms = await self.store.find_pending_asks(
            int(self.conf.get("ask_max_per_time", 5) or 5)
        )
        if not atoms:
            return
        owner = self.owner_id
        if not owner:
            return
        platform = await self._platform_name()
        if not platform:
            return

        lines = ["有几句话我拿不准是什么意思，你帮我判一下："]
        for i, a in enumerate(atoms, 1):
            guess = ""
            if isinstance(a.metadata, dict):
                guess = str(a.metadata.get("nature_guess") or "")
            tail = f"（我猜是{guess}，不敢定）" if guess else "（我判不出来）"
            who = f"{a.who_name}：" if a.who_name else ""
            lines.append(f"{i}. {who}{a.content[:60]} {tail}")
        lines.append("")
        lines.append("回我一声就行，我记下来以后就按这个判。")

        try:
            await self.context.send_message(
                f"{platform}:FriendMessage:{owner}",
                MessageChain().message("\n".join(lines)),
            )
            await self.store.mark_asked([a.atom_id for a in atoms])
            self._last_ask = time.time()
            logger.info(f"[human_like_mem] 已问主人 {len(atoms)} 条")
        except Exception as e:
            logger.warning(f"[human_like_mem] 发问失败: {e!r}")

    async def _platform_name(self) -> str:
        try:
            for p in getattr(self.context.platform_manager, "platform_insts", []) or []:
                pid = str(getattr(p, "id", "") or getattr(p, "name", "") or "").strip()
                if pid:
                    return pid
        except Exception:
            pass
        # 兜底：从记忆里的真实会话 ID 推
        try:
            if self.store:
                async with self.store._connect() as db:
                    cur = await db.execute(
                        "SELECT source_session_id FROM memories "
                        "WHERE source_session_id LIKE '%:%:%' ORDER BY id DESC LIMIT 1"
                    )
                    row = await cur.fetchone()
                if row and row[0]:
                    return str(row[0]).split(":")[0].strip()
        except Exception:
            pass
        return ""

    # ---------- 工具 ----------

    def _recall_line(self, atom, *, is_group: bool) -> str:
        """一条记忆 → 给人看的一行：换人称 + 标日期（跟注入用的同一套规则）。"""
        try:
            from .core.injector import format_atom

            line = format_atom(
                atom, is_group=is_group, normalize=True, date_hint=True
            )
            if line.startswith("- "):
                line = line[2:]
            # 私聊且是主人相关的记忆：「他」八成指主人，换成「你」，省得她对着人说「他」
            if not is_group and bool(self.conf.get("recall_pronoun_to_you", True)):
                try:
                    if int(getattr(atom, "with_owner", 0) or 0):
                        import re as _re

                        line = _re.sub(r"(?<!其)他(?!们)", "你", line)
                except (TypeError, ValueError):
                    pass
            return f"- (#{int(getattr(atom, 'atom_id', 0) or 0)}) {line}"
        except Exception as e:
            logger.debug(f"[human_like_mem] 格式化回忆失败: {e!r}")
            return f"- (#{int(getattr(atom, 'atom_id', 0) or 0)}) {atom.content} — {human_age(atom.create_time)}"

    @filter.llm_tool(name="recall_memory")
    async def recall_memory(self, event: AstrMessageEvent, query: str = "", limit: int = 5):
        '''查自己的长期记忆。主人问「你记得…」「我们之前说过…」时用。

        Args:
            query(string): 要查什么，比如「主人对回消息的要求」
            limit(number): 最多返回几条，默认 5
        '''
        if self.store is None:
            return "记忆还没准备好。"
        q = str(query or getattr(event, "message_str", "") or "").strip()
        atoms = await self.store.search_atoms(q, limit=max(1, min(20, int(limit or 5))))
        if not atoms:
            # 想不起来 = 可能真不知道：记下来，学习系统会去补
            try:
                if bool(self.conf.get("unknown_enabled", True)):
                    await self.store.record_unknown(q, source="recall", note="想回忆但没想起来")
            except Exception:
                pass
            return "没想起来相关的。"
        is_group = "GroupMessage" in str(event.unified_msg_origin or "")
        lines = ["想起来这些："]
        for a in atoms:
            lines.append(self._recall_line(a, is_group=is_group))
            await self.store.touch(a.atom_id)
        return "\n".join(lines)

    @filter.llm_tool(name="recall_detail")
    async def recall_detail(
        self, event: AstrMessageEvent, query: str = "", session_id: str = "", limit: int = 10
    ):
        '''翻回原始对话原文。主人问「那天我们具体说了啥」「你原话怎么说的」时用。

        Args:
            query(string): 关键词，比如「猫」或「生日」
            session_id(string): 要翻哪段对话，留空 = 当前这段
            limit(number): 最多返回几条，默认 10
        '''
        if self.conv is None:
            return "对话归档还没准备好。"
        q = str(query or "").strip()
        sid = str(session_id or event.unified_msg_origin or "").strip()
        if not q and not sid:
            return "要告诉我查什么，或者在哪段对话里翻。"
        try:
            msgs = await self.conv.search_messages(
                keyword=q, session_id=sid, limit=max(1, min(50, int(limit or 10)))
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] recall_detail 失败: {e!r}")
            return "翻原文的时候出错了。"
        if not msgs:
            return "没翻到相关的原文。"
        is_group = "GroupMessage" in str(event.unified_msg_origin or "")
        lines = []
        for m in msgs:
            ts = float(m.get("create_time") or 0)
            t = time.strftime("%m-%d %H:%M", time.localtime(ts))
            raw = str(m.get("content") or "")[:200]
            try:
                from .core.injector import normalize_text

                raw = normalize_text(raw, is_group=is_group)
            except Exception:
                pass
            who = "我" if m.get("is_bot") else (m.get("sender_name") or m.get("sender_id") or "?")
            if m.get("is_bot"):
                who = "我"
            elif who not in ("我", "你", "主人"):
                try:
                    from .core.injector import normalize_text

                    who = normalize_text(who, is_group=is_group)
                except Exception:
                    pass
            lines.append(f"[{t}·{human_age(ts)}] {who}：{raw}")
        return "\n".join(lines)

    @filter.llm_tool(name="remember_this")
    async def remember_this(self, event: AstrMessageEvent, content: str = "", importance: float = 0.8):
        '''主人明确让你记住某件事时用（「记住这个」「别忘了」）。

        Args:
            content(string): 要记住的事，一句话说清
            importance(number): 重要性 0~1，默认 0.8
        '''
        if self.store is None or self.conv is None:
            return "记忆还没准备好。"
        text = str(content or "").strip()
        if not text:
            return "要记的内容是空的。"
        try:
            session_id = str(event.unified_msg_origin or "")
            mem = Memory(
                content=text, summary=text, personality_summary=text,
                key_facts=[text], importance=max(0.0, min(1.0, float(importance))),
                session_id=session_id, source_session_id=session_id,
                is_group="GroupMessage" in session_id,
                metadata={"source": "tool_memorize", "pinned": True},
            )
            await self.store.add_memory(mem)
            atom = Atom(
                memory_id=mem.memory_id, content=text,
                mtype="fact", nature="fact", nature_conf=0.9, nature_source="owner",
                who_id=str(event.get_sender_id() or ""),
                who_name=str(event.get_sender_name() or ""),
                said_at=time.time(), source="group" if "GroupMessage" in session_id else "private",
                status=AtomStatus.ACTIVE.value, importance=mem.importance,
                session_id=session_id,
                metadata={"pinned": True},
            )
            await self.store.add_atoms([atom], enable_dedup=False)
            return f"记住了：{text[:50]}"
        except Exception as e:
            logger.error(f"[human_like_mem] 记忆写入失败: {e!r}")
            return "没记上。"

    @filter.llm_tool(name="correct_memory")
    async def correct_memory(
        self, event: AstrMessageEvent, atom_id: int = 0, keyword: str = "",
        new_nature: str = "", reason: str = "",
    ):
        '''主人说某条记忆判错了（比如「这条不是玩笑」）时用，把它的性质改过来。

        Args:
            atom_id(number): 记忆 id，知道的话直接给
            keyword(string): 不知道 id 就用关键词找
            new_nature(string): 改成什么：joke/scold/request/fact/question/emotion
            reason(string): 为什么判错（可选）
        '''
        valid = ("joke", "scold", "request", "fact", "question", "emotion")
        n = str(new_nature or "").strip()
        if n not in valid:
            return f"性质只能是：{'/'.join(valid)}"
        if self.store is None:
            return "记忆还没准备好。"
        target = None
        if atom_id:
            target = await self.store.get_atom(int(atom_id))
        elif keyword:
            hits = await self.store.search_atoms(keyword, limit=3)
            target = hits[0] if hits else None
        if target is None:
            return "没找到要改的那条。"
        ok = await self.store.update_nature(
            target.atom_id, n,
            reason=str(reason or ""),
            changed_by="owner",
        )
        if not ok:
            return "改的时候出错了。"
        # 记下来，以后定性参考
        try:
            path = os.path.join(self.data_dir, "corrections.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "ts": time.time(), "atom_id": target.atom_id,
                    "content": target.content[:200],
                    "old": target.nature, "new": n, "reason": str(reason or "")[:200],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return f"改好了：从「{target.nature or '未定性'}」改成「{n}」"

    # ---------- 人际关系的工具 ----------

    @filter.llm_tool(name="who_is")
    async def who_is(self, event: AstrMessageEvent, name: str = "", qq: str = ""):
        '''查一个人：他有哪些叫法、跟谁是什么关系。主人问「某某是谁」「他跟我什么关系」时用。

        Args:
            name(string): 名字/昵称/外号
            qq(string): QQ 号（知道的话更准）
        '''
        if self.people is None:
            return "人库还没准备好。"
        try:
            pid = await self.people.resolve(qq=qq, name=name, create_if_missing=False)
            if not pid or str(pid).startswith("p_unk_"):
                return f"我没认出来 {name or qq} 是谁。"
            card = await self.people.describe(pid)
            lines = [f"{name or qq}（{pid}）"]
            if card["tags"]:
                calls = "、".join(f"{t['value']}({t['kind']})" for t in card["tags"][:6])
                lines.append(f"叫法：{calls}")
            if card["relations"]:
                lines.append("关系：")
                for r in card["relations"][:8]:
                    other = r["b_id"] if r["a_id"] == pid else r["a_id"]
                    score = float(r.get("confidence") or 0)
                    if r.get("source") == "inferred" or score < 0.5:
                        tag = "（我猜的，没验证）"
                    elif score < 0.9:
                        tag = f"（只有一方说过 {score:.2f}）"
                    else:
                        tag = f"（多方印证 {score:.2f}）"
                    lines.append(f"  - 跟 {other} 是{r['rel_type']}{tag}")
            else:
                lines.append("关系：还没记过")
            return "\n".join(lines)
        except Exception as e:
            logger.warning(f"[human_like_mem] who_is 失败: {e!r}")
            return "查人的时候出错了。"

    @filter.llm_tool(name="relate")
    async def relate(
        self, event: AstrMessageEvent, a: str = "", b: str = "",
        rel_type: str = "", said_by: str = "", guessed: bool = False, note: str = "",
        tone: str = "",
    ):
        '''记两个人是什么关系。**单方说了不算定论**，要多方印证。

        Args:
            a(string): 一方（名字或 QQ 号）
            b(string): 另一方
            rel_type(string): 关系：家人/恋人/朋友/同事/同学/主仆/师徒/熟人/陌生人/敌对
            said_by(string): 是谁说的（名字或 QQ 号）。留空 = 主人说的
            guessed(bool): 是你自己推测出来的吗？是的话只当线索
            note(string): 原话或备注
            tone(string): 我对这个人的真实感受，一句话（比如「见到他会开心，也怕他嫌我话多」）
        '''
        if self.people is None:
            return "人库还没准备好。"
        valid = ("家人", "恋人", "朋友", "同事", "同学", "主仆", "师徒", "熟人", "陌生人", "敌对")
        rt = str(rel_type or "").strip()
        if rt not in valid:
            return f"关系只能是：{'/'.join(valid)}"
        if not a or not b:
            return "要告诉我两个人分别是谁。"
        try:
            a_id = await self.people.resolve(name=str(a), create_if_missing=True)
            b_id = await self.people.resolve(name=str(b), create_if_missing=True)
            if not a_id or not b_id or a_id == b_id:
                return "这两个人没分清，先不记。"

            # 判断是谁说的 → 决定这条证据的分量
            speaker = str(said_by or "").strip()
            sender = str(event.get_sender_id() or "")
            owner = self.owner_id
            if guessed:
                kind, speaker = "inferred", "self"
            elif not speaker or speaker == owner or sender == owner:
                kind, speaker = "owner", "owner"
            else:
                # 说的人是当事人之一吗？
                pid = await self.people.resolve(name=speaker, create_if_missing=False)
                kind = "party" if pid in (a_id, b_id) else "other"
                speaker = pid or speaker

            res = await self.people.verify_relation(
                a_id, b_id, rt, speaker=speaker, speaker_kind=kind,
                quote=str(note or ""),
            )
            # 有底色就顺手记上（「我」对某人的感受）
            if tone and str(tone).strip():
                try:
                    from .core.people import ME_ID

                    await self.people.set_tone(
                        ME_ID, b_id, str(tone), rel_type=rt,
                        reason=str(note or ""), changed_by=self._bot_display_name(),
                    )
                except Exception as e:
                    logger.debug(f"[human_like_mem] 记底色失败: {e!r}")
            if not res.get("ok"):
                return f"没记上：{res.get('reason')}"

            status_cn = {
                "single": "只有一方说过，不算定论",
                "confirmed": "多方印证",
                "conflicted": "跟已有的说法矛盾，先存疑",
            }.get(res["status"], res["status"])
            return (
                f"记下了：{a} 和 {b} 是{rt}。"
                f"信任度 {res['confidence']}（{res['source_count']} 个来源，{status_cn}）"
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] relate 失败: {e!r}")
            return "记关系的时候出错了。"


    @filter.llm_tool(name="how_i_feel_about")
    async def how_i_feel_about(self, event: AstrMessageEvent, name: str = ""):
        '''查「我对这个人是什么感受」。主人问「你怎么看某某」时用。

        Args:
            name(string): 名字或 QQ 号
        '''
        if self.people is None:
            return "人库还没准备好。"
        try:
            from .core.people import ME_ID

            pid = await self.people.resolve(name=str(name or ""), create_if_missing=False)
            if not pid:
                return f"我不认识 {name}。"
            tone = await self.people.tone_of(ME_ID, pid)
            if not tone:
                return f"对 {name} 还没想过什么。"
            card = await self.people.describe(pid)
            rtype = ""
            for r in card.get("relations") or []:
                if r.get("a_id") == ME_ID:
                    rtype = str(r.get("rel_type") or "")
                    break
            label = f"（{rtype}）" if rtype else ""
            return f"{name}{label}：{tone}"
        except Exception as e:
            logger.warning(f"[human_like_mem] how_i_feel_about 失败: {e!r}")
            return "查感受的时候出错了。"

    @filter.llm_tool(name="person_card")
    async def person_card(self, event: AstrMessageEvent, name: str = ""):
        '''查一个人的称呼（外号 / 别称 / 爱称）、身份和习惯。

        主人问「我平时怎么喊他」「他有什么习惯」「某人的外号是什么」时用。

        Args:
            name(string): 名字、外号或爱称
        '''
        if self.store is None:
            return "还没准备好。"
        key = str(name or "").strip()
        if not key:
            return "要查谁？"
        try:
            card = await self.store.get_person_card(key)
            if card is None:
                hits = await self.store.match_person_cards(key, limit=1)
                card = hits[0] if hits else None
        except Exception as e:
            logger.debug(f"[human_like_mem] 查人物卡失败: {e!r}")
            return "查人物卡的时候出错了。"
        if card is None:
            return f"我还不认识 {key}。"
        parts = [str(card.get("name") or key)]
        aliases = card.get("aliases") or []
        if aliases:
            parts.append(
                "叫法：" + "、".join(f"{a['text']}({a.get('kind') or '外号'})" for a in aliases[:8])
            )
        if card.get("relation"):
            parts.append(f"身份：{card['relation']}")
        habits = card.get("habits") or {}
        if isinstance(habits, dict) and habits:
            parts.append("习惯：" + "；".join(f"{k}：{v}" for k, v in habits.items()))
        if card.get("notes"):
            parts.append(str(card["notes"]))
        return "；".join(parts)

    def _learning_db(self) -> str:
        """学习库（只读；v2.0 起并入 Humanlike_AloneTime，兼容旧目录）。"""
        try:
            root = os.path.dirname(self.data_dir)
            for folder in ("Humanlike_AloneTime", "Humanlike_Learning"):
                cand = os.path.join(root, folder, "learning.db")
                if os.path.exists(cand):
                    return cand
        except Exception:
            pass
        return ""

    async def _collect_evidence(self, question: str) -> list[dict]:
        """把这个问题的所有家底摆出来：记忆 / 知识 / 学过的。"""
        evidence: list[dict] = []
        try:
            for a in await self.store.search_atoms(question, limit=3):
                evidence.append(
                    {
                        "kind": "记忆",
                        "text": f"{str(a.content)[:110]}（{human_age(a.create_time)}）",
                    }
                )
        except Exception:
            pass
        try:
            for r in await self.store.search_knowledge(question, limit=3):
                evidence.append(
                    {"kind": "知识", "text": f"{str(r.get('content') or '')[:140]}"}
                )
        except Exception:
            pass
        # 她学过的：按字面重合度挑，别硬塞
        try:
            lp = self._learning_db()
            if lp:
                chars = {c for c in question if "\u4e00" <= c <= "\u9fff"}
                uri = f"file:{lp.replace(os.sep, '/')}?mode=ro"
                async with aiosqlite.connect(uri, uri=True) as db:
                    cur = await db.execute(
                        "SELECT topic, content FROM learnings ORDER BY id DESC LIMIT 200"
                    )
                    for topic, content in await cur.fetchall():
                        t = str(topic or "")
                        if not t:
                            continue
                        overlap = len(chars & {c for c in t if "\u4e00" <= c <= "\u9fff"})
                        if overlap >= 2:
                            evidence.append(
                                {"kind": "学过", "text": f"{t[:60]}：{str(content or '')[:80]}"}
                            )
                        if len(evidence) >= 8:
                            break
        except Exception:
            pass
        return evidence[:8]

    async def _judge_knowledge(self, question: str) -> dict:
        """问模型：这个问题你到底知不知道。带缓存，失败返回 {}。"""
        if self.store is None:
            return {}
        if not bool(self.conf.get("judge_enabled", True)):
            return {}
        q = str(question or "").strip()
        if not q:
            return {}
        now = time.time()
        cache: dict = getattr(self, "_judge_cache", None) or {}
        self._judge_cache = cache
        key = q[:120]
        hit = cache.get(key)
        if hit and now - float(hit[0]) < float(self.conf.get("judge_cache_sec", 600) or 600):
            return hit[1]
        try:
            provider = self.context.get_using_provider()
        except Exception:
            provider = None
        if provider is None:
            return {}
        evidence = await self._collect_evidence(q)
        sys_p, user_p = selfcheck.build_judge_prompt(
            q, evidence, bot_name=str(self.conf.get("bot_name") or "我")
        )
        try:
            resp = await asyncio.wait_for(
                provider.text_chat(prompt=user_p, system_prompt=sys_p, contexts=[]),
                timeout=float(self.conf.get("judge_timeout", 30) or 30),
            )
            raw = str(getattr(resp, "completion_text", "") or "")
        except Exception as e:
            logger.debug(f"[human_like_mem] 知识自检失败: {e!r}")
            return {}
        got = selfcheck.parse_judge(raw)
        if not got:
            logger.debug(f"[human_like_mem] 自检结果解析失败: {raw[:100]}")
            return {}
        got["evidence_n"] = len(evidence)
        cache[key] = (now, got)
        if len(cache) > 200:
            self._judge_cache = dict(list(cache.items())[-100:])
        # 自检只做临场边界提示 + 触发去学；不再写 unknowns
        # （unknowns 只留给「回忆/查工具真的没找到」）
        if float(got.get("p") or 0) < selfcheck.MAYBE_AT:
            if bool(self.conf.get("learn_on_unknown", True)):
                try:
                    await self._request_learn(
                        q, str(got.get("missing") or got.get("reason") or "")[:200]
                    )
                except Exception:
                    pass
        return got

    async def _request_learn(self, topic: str, reason: str = "") -> None:
        """把「她不知道」写进学习插件的待办，让它 30 秒内看见。"""
        try:
            cand = ""
            root = os.path.dirname(self.data_dir)
            for folder in ("Humanlike_AloneTime", "Humanlike_Learning"):
                p2 = os.path.join(root, folder, "learning.db")
                if os.path.exists(p2):
                    cand = p2
                    break
            if not cand:
                return
            t = str(topic or "").strip()[:120]
            if not t:
                return
            async with aiosqlite.connect(cand, timeout=8) as db:
                await db.execute("PRAGMA busy_timeout = 5000")
                await db.execute(
                    "CREATE TABLE IF NOT EXISTS learn_requests ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL, "
                    "reason TEXT DEFAULT '', status TEXT DEFAULT 'pending', "
                    "created_at REAL NOT NULL, handled_at REAL DEFAULT 0)"
                )
                await db.execute(
                    "INSERT INTO learn_requests(topic, reason, status, created_at) "
                    "VALUES (?, ?, 'pending', ?)",
                    (t, str(reason or "")[:200], time.time()),
                )
                await db.commit()
        except Exception as e:
            logger.debug(f"[human_like_mem] 递学习请求失败: {e!r}")

    # ---------- 工具自识 / 跨插件参数 ----------

    def _tools_summary(self, limit: int = 12, query: str = "") -> tuple[int, list[str]]:
        """她手上有什么工具（名字 + 一句话）。"""
        try:
            full = self.context.get_llm_tool_manager().get_full_tool_set()
        except Exception:
            return 0, []
        tools = list(getattr(full, "tools", []) or [])
        items = []
        for t in tools:
            name = str(getattr(t, "name", "") or "")
            desc = str(getattr(t, "description", "") or "").strip().replace("\n", " ")
            if not name:
                continue
            if query and query not in name and query not in desc:
                continue
            items.append(f"{name}（{desc[:24]}）" if desc else name)
        return len(tools), items[:limit]

    def _tools_line(self) -> str:
        total, items = self._tools_summary(limit=10)
        if not total:
            return ""
        return (
            f"[你手上的工具] 一共 {total} 个，比如：{('、'.join(items))}……\n"
            "（要查东西、要动手时自己调，不用先问主人；也可以直接说「我去查查」。）"
        )

    @staticmethod
    def _fmt_param_value(value) -> str:
        try:
            if isinstance(value, float):
                return f"{value:g}"
        except Exception:
            pass
        return str(value)

    def _format_boundary(self, judge: dict) -> str:
        """把自检结果写成一句行为约束（把握高就不写）。"""
        try:
            p = float(judge.get("p") or 0)
        except (TypeError, ValueError):
            return ""
        if p >= selfcheck.KNOW_AT:
            return ""
        reason = str(judge.get("reason") or "").strip()
        missing = str(judge.get("missing") or "").strip()
        if p >= selfcheck.MAYBE_AT:
            text = f"[说之前先掂量] 你只有大概印象（把握 {p:.2f}）"
            if reason:
                text += f"：{reason}"
            return text + "。别把话说死，细节拿不准就别补。"
        text = f"[说之前先掂量] 这个问题你其实不知道（把握 {p:.2f}）"
        if reason:
            text += f"：{reason}"
        if missing:
            text += f"；缺的是：{missing}"
        return text + "。不知道就说不知道，别编；可以说「我没学过这个」，也可以说「回头我去查查」。"

    @filter.llm_tool(name="my_tools")
    async def my_tools(self, event: AstrMessageEvent, query: str = ""):
        '''看看自己手上有哪些工具能用（要查东西/动手之前先看一眼）。

        Args:
            query(string): 想找哪类工具，留空看全部
        '''
        total, items = self._tools_summary(limit=40, query=str(query or "").strip())
        if not total:
            return "现在没有可用工具。"
        if not items:
            return f"一共 {total} 个工具，但没找到跟「{query}」相关的。"
        return f"我手上有 {total} 个工具，相关的有：\n" + "\n".join(f"- {x}" for x in items)

    @filter.llm_tool(name="set_plugin_param")
    async def set_plugin_param(
        self,
        event: AstrMessageEvent,
        plugin: str = "",
        key: str = "",
        value: str = "",
        reason: str = "",
    ):
        '''调整别的插件（或者自己）的运行参数，比如把记忆的遗忘速度调慢。

        Args:
            plugin(string): memory / personality / learning
            key(string): 参数名，比如 ttl_scale（越大忘得越慢）、recall_top_k
            value(string): 新值，数字或 true/false
            reason(string): 为什么要调（会记下来）
        '''
        scope = str(plugin or "").strip().lower()
        alias = {
            "记忆": "memory", "memory": "memory",
            "人格": "personality", "personality": "personality",
            "学习": "learning", "learning": "learning",
        }
        scope = alias.get(scope, scope)
        if scope not in ("memory", "personality", "learning"):
            return "只能调 memory / personality / learning 这三个。"
        k = str(key or "").strip()
        if not k:
            return "要调哪个参数？"
        raw = str(value or "").strip()
        try:
            parsed = json.loads(raw) if raw.lower() in ("true", "false") else float(raw)
            if raw.lower() in ("true", "false"):
                parsed = raw.lower() == "true"
        except Exception:
            parsed = raw
        try:
            store = self.params if scope == "memory" else ParamStore(self.data_dir, scope)
            ok, msg, actual = await store.set(
                k, parsed, by="self", reason=str(reason or "")[:200]
            )
            if not ok:
                specs = params_specs.get(scope) or {}
                return f"改不了：{msg}。可调的有：{', '.join(specs) or '（空）'}"
            if scope == "memory":
                await self._refresh_params()
            return f"改好了：{scope}.{k} = {self._fmt_param_value(actual)}"
        except Exception as e:
            logger.debug(f"[human_like_mem] 改参数失败: {e!r}")
            return "改参数的时候出错了。"

    @filter.llm_tool(name="do_i_know")
    async def do_i_know(self, event: AstrMessageEvent, topic: str = ""):
        '''查自己到底知不知道某件事（三档：知道 / 大概 / 不知道）。

        主人问「你知道吗」「你了解吗」，或者你不确定自己有没有把握时用。

        Args:
            topic(string): 要判断的话题
        '''
        if self.store is None:
            return "记忆还没准备好。"
        q = str(topic or "").strip()
        if not q:
            return "要判断什么？"
        # 先让模型对着证据判一次（准）
        judge = await self._judge_knowledge(q)
        if judge:
            p = float(judge.get("p") or 0)
            label = str(judge.get("label") or "")
            reason = str(judge.get("reason") or "").strip()
            missing = str(judge.get("missing") or "").strip()
            tail = f"（把握 {p:.2f}）"
            if reason:
                tail += f"：{reason}"
            if p >= selfcheck.KNOW_AT:
                return f"知道{tail}"
            if p >= selfcheck.MAYBE_AT:
                return f"大概知道{tail}。说的时候我会说「大概」，不把细节说死。"
            extra = f"缺的是：{missing}" if missing else "我得去学一下。"
            return f"不知道{tail}。{extra}"
        # 自检不可用时的退路：按检索条数粗判（不如模型准）
        atoms = []
        rows = []
        try:
            atoms = await self.store.search_atoms(q, limit=3)
        except Exception:
            atoms = []
        try:
            rows = await self.store.search_knowledge(q, limit=3)
        except Exception:
            rows = []
        sure = [r for r in rows if float(r.get("confidence") or 0) >= 0.6]
        if sure or len(atoms) >= 2:
            evidence = []
            if sure:
                evidence.append("知识库里有「" + str(sure[0].get("content") or "")[:40] + "」")
            if atoms:
                evidence.append(f"记忆里有 {len(atoms)} 条相关")
            return "知道。" + "；".join(evidence)
        if atoms or rows:
            evidence = []
            if rows:
                evidence.append("知识库里有点印象（把握不高）")
            if atoms:
                evidence.append(f"记忆里只有 {len(atoms)} 条")
            return "大概知道。" + "；".join(evidence) + "。要说的话我会说「大概」，别当成确定的事。"
        try:
            await self.store.record_unknown(q, source="tool", note="她查过，答不上来")
        except Exception:
            pass
        return f"不知道。「{q}」我没学过、也没记过相关的事。我记下来了，回头去学。"

    @filter.llm_tool(name="recall_knowledge")
    async def recall_knowledge(self, event: AstrMessageEvent, query: str = "", limit: int = 3):
        '''查自己学过的知识（学科常识、某个人的习惯性格、技能）。

        Args:
            query(string): 想查什么，比如「猫为什么喜欢纸箱」「主人的习惯」
            limit(number): 最多几条，默认 3
        '''
        if self.store is None:
            return "知识库还没准备好。"
        q = str(query or "").strip()
        try:
            rows = await self.store.search_knowledge(q, limit=max(1, min(8, int(limit or 3))))
        except Exception:
            return "翻不到知识。"
        if not rows:
            try:
                if bool(self.conf.get("unknown_enabled", True)):
                    await self.store.record_unknown(q, source="knowledge", note="查知识库没查到")
            except Exception:
                pass
            return "这个我没学过。"
        label = {"subject": "学科", "person": "某人", "common": "常识", "skill": "技能", "self": "经历"}
        out = ["我学到的："]
        for r in rows:
            tag = label.get(str(r.get("category") or ""), "")
            out.append(
                f"- {str(r.get('content') or '')[:100]}"
                + (f"（{tag}）" if tag else "")
            )
        return "\n".join(out)

    @filter.llm_tool(name="memory_status")
    async def memory_status(self, event: AstrMessageEvent):
        '''看一眼自己的记忆状况（有多少条、各状态多少）。'''
        if self.store is None:
            return "记忆还没准备好。"
        stats = await self.store.get_stats()
        atoms = stats.get("atoms", {})
        parts = [f"{k} {v}" for k, v in atoms.items()]
        return (
            f"记忆 {stats.get('memories', 0)} 条，原子 {sum(atoms.values())} 个："
            + "、".join(parts)
        )


__all__ = ["LingguangMemory"]
