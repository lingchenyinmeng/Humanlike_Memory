"""Human-like Memory · SQLite 存储。

两张表：
  memories  长期记忆（一次对话总结一条）
  atoms     原子（从记忆里拆出来的细粒度事实，带性质与生命周期）

原子另建 FTS5 索引，召回就靠它（不引入向量库，省掉 Ollama / faiss 依赖）。
"""
from __future__ import annotations

import asyncio
import difflib
import json
import re
import time
from contextlib import asynccontextmanager
from typing import Any

import aiosqlite

from astrbot.api import logger

from . import levels
from .models import Atom, AtomStatus, Memory


def _json_list(raw) -> list[str]:
    """解析 JSON 数组字段，坏了就当空。"""
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:
        return []


def _norm(text: str) -> str:
    """归一化用于查重：去掉空白和标点。"""
    s = str(text or "").strip().lower()
    return re.sub(r"[\s，。、；：！？,.;:!?\"'（）()\[\]【】]+", "", s)


_NEG_CHARS = ("不", "没", "别", "勿", "未", "无", "甭")
# 这些词里的「不/别/无」不是否定，先摘掉再判
_NEG_FALSE_FRIENDS = (
    "别人", "特别", "区别", "告别", "类别", "级别",
    "不错", "不少", "不过", "不仅", "不但", "不管", "不但",
    "无论", "无法", "无比", "无数", "不好意思", "差不多",
)


def negation_signature(text: str) -> frozenset[str]:
    """抽「否定签名」：这句话里用了哪些否定字（先摘掉假否定词）。"""
    t = str(text or "")
    for w in _NEG_FALSE_FRIENDS:
        if w in t:
            t = t.replace(w, "")
    return frozenset(ch for ch in _NEG_CHARS if ch in t)


def negation_conflict(a: str, b: str) -> bool:
    """两句的否定情况对不上 → 意思多半相反，不能当成同一件事。"""
    return negation_signature(a) != negation_signature(b)


def _similar(a: str, b: str, *, guard: bool = True) -> float:
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    # 「我喜欢猫」和「我不喜欢猫」字面很像，意思相反，先拦掉
    if guard and negation_conflict(a, b):
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.95
    return difflib.SequenceMatcher(None, na, nb).ratio()


class MemoryStore:
    """记忆存储。所有方法都是 async，内部用 aiosqlite。"""

    def __init__(self, db_path: str, config: dict | None = None):
        self.db_path = db_path
        self.config = config or {}
        # 语义检索（可选）：由插件初始化时注入，没注入就纯关键词
        self.vector_index = None
        self.embedding_client = None

    # ---------- 配置 ----------

    @property
    def staging_enabled(self) -> bool:
        return bool(self.config.get("staging_enabled", True))

    @property
    def staging_ttl_days(self) -> float:
        hours = float(self.config.get("staging_ttl_hours", 48) or 48)
        return max(1.0 / 24.0, hours / 24.0)

    @property
    def similar_threshold(self) -> float:
        return float(self.config.get("staging_similarity_threshold", 0.85) or 0.85)

    @property
    def supersede_enabled(self) -> bool:
        """新旧说法冲突时，是否保留旧条并标记取代关系。"""
        return bool(self.config.get("supersede_enabled", True))

    @property
    def review_enabled(self) -> bool:
        """普通记忆是否按档位定期复习（并入活化，不发新通道）。"""
        return bool(self.config.get("review_enabled", True))

    @property
    def levels_enabled(self) -> bool:
        return bool(self.config.get("levels_enabled", True))

    @property
    def drop_threshold(self) -> float:
        raw = self.config.get("importance_drop_threshold", 0.3)
        # 注意：不能用 `raw or 0.3`——0.0 是 falsy，会被错误地当成 0.3
        return 0.3 if raw is None else float(raw)

    @property
    def dormant_keep_days(self) -> float:
        return float(self.config.get("dormant_keep_days", 7) or 7)

    @property
    def promote_min_reinforce(self) -> int:
        return max(1, int(self.config.get("promote_min_reinforce", 2) or 2))

    @property
    def promote_min_conf(self) -> float:
        return float(self.config.get("promote_min_confidence", 0.8) or 0.8)

    @property
    def promote_by_importance(self) -> float:
        """重要性到这个值，不用等定性也能转正。"""
        raw = self.config.get("promote_by_importance", 0.65)
        return 0.65 if raw is None else float(raw)

    @property
    def promote_fact_conf(self) -> float:
        """陈述/承诺类专用的低门槛。

        fact 是「一件事发生了」，本来就不需要判「是玩笑还是真骂」。
        硬要求它跟 joke/scold 一样到 0.8，等于让陈述句先证明自己是陈述句——
        这就是大部分记忆永远转不正的原因。
        """
        raw = self.config.get("promote_fact_confidence", 0.55)
        return 0.55 if raw is None else float(raw)

    def should_promote(
        self,
        *,
        mtype: str,
        nature_conf: float,
        importance: float,
        reinforce_count: int,
        nature: str = "",
    ) -> bool:
        """能不能从暂存区转正。四个口子，任一满足。"""
        # ① 被反复提到
        if reinforce_count >= self.promote_min_reinforce:
            return True
        # ② 定性够确定
        if nature_conf >= self.promote_min_conf:
            return True
        # ③ 陈述 / 承诺 / 夸奖类：不靠"判性质"也能进
        #    夸奖只是记下一句好话，判错代价很小，没必要跟"真骂"用同一个门槛
        if mtype in ("fact", "promise", "praise") and nature_conf >= self.promote_fact_conf:
            return True
        # ④ 事情本身重要
        if float(importance or 0) >= self.promote_by_importance:
            return True
        return False

    # ---------- 连接 ----------

    @asynccontextmanager
    async def _connect(self):
        db = await aiosqlite.connect(self.db_path)
        try:
            await db.execute("PRAGMA journal_mode = WAL")
            await db.execute("PRAGMA busy_timeout = 10000")
            db.row_factory = aiosqlite.Row
            yield db
        finally:
            await db.close()

    # ---------- 建表 ----------

    async def initialize(self) -> None:
        import os

        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        async with self._connect() as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    content TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    personality_summary TEXT DEFAULT '',
                    key_facts TEXT DEFAULT '[]',
                    topics TEXT DEFAULT '[]',
                    participants TEXT DEFAULT '[]',
                    participant_identities TEXT DEFAULT '[]',
                    sentiment TEXT DEFAULT 'neutral',
                    importance REAL DEFAULT 0.5,
                    session_id TEXT DEFAULT '',
                    persona_id TEXT DEFAULT '',
                    source_session_id TEXT DEFAULT '',
                    is_group INTEGER DEFAULT 0,
                    create_time REAL NOT NULL,
                    status TEXT DEFAULT 'active',
                    metadata TEXT DEFAULT '{}'
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS atoms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    layer TEXT DEFAULT '',
                    mtype TEXT DEFAULT '',
                    subtype TEXT DEFAULT '',
                    classify_conf REAL DEFAULT 0,
                    nature TEXT DEFAULT '',
                    nature_conf REAL DEFAULT 0,
                    nature_source TEXT DEFAULT '',
                    nature_reason TEXT DEFAULT '',
                    nature_evidence TEXT DEFAULT '',
                    nature_by TEXT DEFAULT '',
                    nature_ver INTEGER DEFAULT 0,
                    who_id TEXT DEFAULT '',
                    who_name TEXT DEFAULT '',
                    person_ids TEXT DEFAULT '[]',
                    said_at REAL DEFAULT 0,
                    context TEXT DEFAULT '[]',
                    source TEXT DEFAULT '',
                    with_owner INTEGER DEFAULT 0,
                    partition_key TEXT DEFAULT '',
                    topic TEXT DEFAULT '',
                    privacy TEXT DEFAULT '',
                    evidence TEXT DEFAULT '',
                    recall_count INTEGER DEFAULT 0,
                    valence REAL DEFAULT 0.0,
                    arousal REAL DEFAULT 0.0,
                    status TEXT DEFAULT 'candidate',
                    importance REAL DEFAULT 0.5,
                    create_time REAL NOT NULL,
                    last_access REAL NOT NULL,
                    last_reinforce REAL DEFAULT 0,
                    reinforce_count INTEGER DEFAULT 0,
                    ttl_days REAL DEFAULT 2,
                    expires_at REAL NOT NULL,
                    session_id TEXT DEFAULT '',
                    persona_id TEXT DEFAULT '',
                    metadata TEXT DEFAULT '{}'
                )
                """
            )
            # 老库迁移：这些列是后来加上的，CREATE TABLE IF NOT EXISTS 不会补
            _new_cols = {
                "layer": "TEXT DEFAULT ''",
                "mtype": "TEXT DEFAULT ''",
                "subtype": "TEXT DEFAULT ''",
                "classify_conf": "REAL DEFAULT 0",
                "nature": "TEXT DEFAULT ''",
                "nature_conf": "REAL DEFAULT 0",
                "nature_source": "TEXT DEFAULT ''",
                "nature_reason": "TEXT DEFAULT ''",
                "nature_evidence": "TEXT DEFAULT ''",
                "nature_by": "TEXT DEFAULT ''",
                "nature_ver": "INTEGER DEFAULT 0",
                "evidence": "TEXT DEFAULT ''",
                "recall_count": "INTEGER DEFAULT 0",
                "valence": "REAL DEFAULT 0.0",
                "arousal": "REAL DEFAULT 0.0",
                "who_id": "TEXT DEFAULT ''",
                "who_name": "TEXT DEFAULT ''",
                "person_ids": "TEXT DEFAULT '[]'",
                "said_at": "REAL DEFAULT 0",
                "context": "TEXT DEFAULT '[]'",
                "source": "TEXT DEFAULT ''",
                "with_owner": "INTEGER DEFAULT 0",
                "partition_key": "TEXT DEFAULT ''",
                "topic": "TEXT DEFAULT ''",
                "privacy": "TEXT DEFAULT ''",
                "nature_meta": "TEXT DEFAULT '{}'",
                "emotion": "TEXT DEFAULT ''",
                "emotion_conf": "REAL DEFAULT 0",
                "emotion_meta": "TEXT DEFAULT '{}'",
                # 分级：0=未定档，1~5；level_by 记谁定的（rule/llm/owner）
                "level": "INTEGER DEFAULT 0",
                "level_reason": "TEXT DEFAULT ''",
                "level_by": "TEXT DEFAULT ''",
                # 新旧冲突：旧条指向取代它的新条
                "superseded_by": "INTEGER DEFAULT 0",
                "superseded_at": "REAL DEFAULT 0",
                # 注入游标：这条上次被贴进上下文是什么时候
                "last_injected_at": "REAL DEFAULT 0",
            }
            cur = await db.execute("PRAGMA table_info(atoms)")
            existing = {row[1] for row in await cur.fetchall()}
            added = []
            for _col, _decl in _new_cols.items():
                if _col not in existing:
                    await db.execute(f"ALTER TABLE atoms ADD COLUMN {_col} {_decl}")
                    added.append(_col)
            if added:
                logger.info(f"[human_like_mem] 老库迁移：补列 {added}")
            # 改判历史：correct_memory 改一次性质就留一条，能回看原来怎么想的
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS atom_nature_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    atom_id INTEGER NOT NULL,
                    old_nature TEXT DEFAULT '',
                    old_reason TEXT DEFAULT '',
                    new_nature TEXT DEFAULT '',
                    new_reason TEXT DEFAULT '',
                    changed_by TEXT DEFAULT '',
                    changed_at REAL NOT NULL
                )
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_nathist_atom ON atom_nature_history(atom_id)"
            )
            # 活化因子：记忆会自己冒出来（hot=聊天中想起，cold=空闲时想起）
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS activations (
                    atom_id INTEGER PRIMARY KEY,
                    kind TEXT DEFAULT 'hot',
                    spark REAL DEFAULT 0.5,
                    hit_count INTEGER DEFAULT 0,
                    last_hit_at REAL DEFAULT 0,
                    followup INTEGER DEFAULT 0,
                    target TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    enabled INTEGER DEFAULT 1,
                    created_at REAL NOT NULL
                )
                """
            )
            # 复习并入活化：next_at 到点才允许命中，review 标记这条是复习种子
            _act_cols = {
                "next_at": "REAL DEFAULT 0",
                "review": "INTEGER DEFAULT 0",
                "review_level": "INTEGER DEFAULT 0",
            }
            cur = await db.execute("PRAGMA table_info(activations)")
            act_existing = {row[1] for row in await cur.fetchall()}
            for _col, _decl in _act_cols.items():
                if _col not in act_existing:
                    await db.execute(f"ALTER TABLE activations ADD COLUMN {_col} {_decl}")
            # 注入游标：记住上几轮贴过哪几条，别连着贴
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS inject_cursor (
                    session_id TEXT PRIMARY KEY,
                    last_atom_ids TEXT DEFAULT '[]',
                    updated_at REAL DEFAULT 0
                )
                """
            )
            # 活化轨迹：这次「突然想起」有没有真的说出口（让她事后知道是自己想起的）
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS spark_log (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT DEFAULT '',
                    atom_id    INTEGER DEFAULT 0,
                    memory     TEXT DEFAULT '',
                    said       TEXT DEFAULT '',
                    created_at REAL DEFAULT 0,
                    noted      INTEGER DEFAULT 0
                )
                """
            )
            # 知识库：学科知识 / 某人的习惯性格 / 常识 / 技能
            # 跟事件记忆分开：事件是「发生过什么」，知识是「我知道什么」
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS knowledge (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    category     TEXT DEFAULT 'common',
                    subject      TEXT DEFAULT '',
                    content      TEXT NOT NULL,
                    source       TEXT DEFAULT '',
                    confidence   REAL DEFAULT 0.7,
                    created_at   REAL NOT NULL,
                    last_used_at REAL DEFAULT 0,
                    use_count    INTEGER DEFAULT 0,
                    mention_count INTEGER DEFAULT 0,
                    last_mention_at REAL DEFAULT 0,
                    depth        INTEGER DEFAULT 0
                )
                """
            )
            # 老库补列（知识库频率 / 学习深度）
            _kcols = {
                row[1]
                for row in await (
                    await db.execute("PRAGMA table_info(knowledge)")
                ).fetchall()
            }
            for _col, _decl in {
                "mention_count": "INTEGER DEFAULT 0",
                "last_mention_at": "REAL DEFAULT 0",
                "depth": "INTEGER DEFAULT 0",
            }.items():
                if _col not in _kcols:
                    await db.execute(f"ALTER TABLE knowledge ADD COLUMN {_col} {_decl}")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_knowledge_cat ON knowledge(category)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_knowledge_subject ON knowledge(subject)"
            )
            # 人物卡：某人怎么称呼（外号/爱称）、什么身份、有什么习惯
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS person_cards (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_key TEXT NOT NULL UNIQUE,
                    name       TEXT DEFAULT '',
                    aliases    TEXT DEFAULT '[]',
                    relation   TEXT DEFAULT '',
                    habits     TEXT DEFAULT '{}',
                    notes      TEXT DEFAULT '',
                    source     TEXT DEFAULT '',
                    updated_at REAL DEFAULT 0
                )
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_person_cards_key ON person_cards(person_key)"
            )
            # 我不知道的事：被问过但答不上来的，攒着催学习
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS unknowns (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic         TEXT NOT NULL UNIQUE,
                    asked_count   INTEGER DEFAULT 1,
                    source        TEXT DEFAULT 'asked',
                    status        TEXT DEFAULT 'open',
                    note          TEXT DEFAULT '',
                    confidence    REAL DEFAULT 0,
                    missing       TEXT DEFAULT '',
                    judge         TEXT DEFAULT '',
                    created_at    REAL NOT NULL,
                    last_asked_at REAL DEFAULT 0,
                    resolved_at   REAL DEFAULT 0
                )
                """
            )
            # 老库补列：自检出来的把握度 / 缺什么
            _ucols = {
                row[1]
                for row in await (await db.execute("PRAGMA table_info(unknowns)")).fetchall()
            }
            for _col, _decl in {
                "confidence": "REAL DEFAULT 0",
                "missing": "TEXT DEFAULT ''",
                "judge": "TEXT DEFAULT ''",
            }.items():
                if _col not in _ucols:
                    await db.execute(f"ALTER TABLE unknowns ADD COLUMN {_col} {_decl}")
            # 情绪库：可扩展（内置 40 条，主人也能加）
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS emotion_lib (
                    code     TEXT PRIMARY KEY,
                    name     TEXT NOT NULL,
                    parent   TEXT DEFAULT '',
                    valence  REAL DEFAULT 0,
                    arousal  REAL DEFAULT 0.5,
                    keywords TEXT DEFAULT '[]',
                    note     TEXT DEFAULT '',
                    builtin  INTEGER DEFAULT 1,
                    enabled  INTEGER DEFAULT 1
                )
                """
            )
            # 定性兜底队列：规则拿不准的原子排队等模型判
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS classify_queue (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    atom_id    INTEGER NOT NULL,
                    kind       TEXT DEFAULT 'both',
                    created_at REAL NOT NULL,
                    tries      INTEGER DEFAULT 0,
                    done       INTEGER DEFAULT 0,
                    result     TEXT DEFAULT ''
                )
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_cq_done ON classify_queue(done, id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_emotion ON atoms(emotion)"
            )
            # 播种情绪库（只在空库时写一次）
            cur = await db.execute("SELECT COUNT(*) FROM emotion_lib")
            if int((await cur.fetchone())[0]) == 0:
                from .emotion import lib_rows

                for e in lib_rows():
                    await db.execute(
                        "INSERT OR IGNORE INTO emotion_lib"
                        "(code, name, parent, valence, arousal, keywords, builtin, enabled) "
                        "VALUES (?, ?, ?, ?, ?, ?, 1, 1)",
                        (
                            e["code"], e["name"], e["parent"], e["valence"],
                            e["arousal"], json.dumps(e["keywords"], ensure_ascii=False),
                        ),
                    )
                logger.info(f"[human_like_mem] 情绪库播种 {len(lib_rows())} 条")
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_mem_time ON memories(create_time)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_mem_session ON memories(session_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_atom_memory ON atoms(memory_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_atom_status ON atoms(status)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_atom_who ON atoms(who_id, create_time)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_atom_partition ON atoms(partition_key)"
            )
            await db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS atoms_fts "
                "USING fts5(content, atom_id UNINDEXED, tokenize='unicode61')"
            )
            await db.commit()
        logger.info(f"[human_like_mem] 存储已就绪: {self.db_path}")

    # ---------- 写：长期记忆 ----------

    async def add_memory(self, mem: Memory) -> int:
        async with self._connect() as db:
            cursor = await db.execute(
                """
                INSERT INTO memories (
                    content, summary, personality_summary, key_facts, topics,
                    participants, participant_identities, sentiment, importance,
                    session_id, persona_id, source_session_id, is_group,
                    create_time, status, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mem.content, mem.summary, mem.personality_summary,
                    json.dumps(mem.key_facts, ensure_ascii=False),
                    json.dumps(mem.topics, ensure_ascii=False),
                    json.dumps(mem.participants, ensure_ascii=False),
                    json.dumps(mem.participant_identities, ensure_ascii=False),
                    mem.sentiment, mem.importance, mem.session_id,
                    mem.persona_id, mem.source_session_id, 1 if mem.is_group else 0,
                    mem.create_time, mem.status,
                    json.dumps(mem.metadata, ensure_ascii=False),
                ),
            )
            mem.memory_id = int(cursor.lastrowid)
            await db.commit()
        return mem.memory_id

    # ---------- 写：原子 ----------

    def _should_drop(self, atom: Atom) -> bool:
        if not self.staging_enabled:
            return False
        if atom.metadata.get("pinned"):
            return False
        th = self.drop_threshold
        if th <= 0:
            return False  # 阈值设成 0 = 明确不要丢（迁移时用）
        return float(atom.importance or 0) < th

    async def _resolve_partition(self, db, atom: Atom) -> str:
        """群聊按时间间隔、私聊按话题算分区键。"""
        if atom.partition_key:
            return atom.partition_key
        who = atom.who_id or atom.session_id or "anon"
        when = float(atom.said_at or atom.create_time or time.time())
        day = time.strftime("%Y%m%d", time.localtime(when))
        if atom.source == "group":
            gap = max(60.0, float(self.config.get("group_partition_gap_minutes", 15) or 15) * 60)
            cursor = await db.execute(
                "SELECT partition_key, said_at FROM atoms "
                "WHERE who_id = ? AND source = 'group' AND said_at > 0 "
                "ORDER BY said_at DESC LIMIT 1",
                (who,),
            )
            row = await cursor.fetchone()
            if row and row["partition_key"] and (when - float(row["said_at"] or 0)) < gap:
                return str(row["partition_key"])
            return f"g:{who}:{day}:{int((when % 86400) // gap)}"
        topic = (atom.topic or "").strip() or "misc"
        return f"p:{who}:{topic}:{day}"

    async def _recover_from_archive(self, db, atom: Atom) -> int:
        """同一件事又被提起了：从遗忘库把它拉回来。

        返回被拉起的 atom_id（0 = 没有相似的）。拉起来之后回到暂存区，
        重新走一遍「定性 → 转正」，而不是直接恢复成正式记忆——
        因为这次提起的语境可能不一样了。
        """
        if not bool(self.config.get("recover_on_repeat", True)):
            return 0
        frags = self._fragments(atom.content, max_pieces=5)
        if not frags:
            return 0
        conds = " OR ".join("content LIKE ?" for _ in frags)
        try:
            cursor = await db.execute(
                f"SELECT id, content FROM atoms WHERE status = ? "
                f"AND COALESCE(superseded_by, 0) = 0 AND ({conds}) LIMIT 80",
                [AtomStatus.ARCHIVED.value, *[f"%{f}%" for f in frags]],
            )
            rows = await cursor.fetchall()
        except Exception as e:
            logger.debug(f"[human_like_mem] 查遗忘库失败: {e!r}")
            return 0

        best_id, best = 0, 0.0
        for row in rows:
            # 被推翻的旧说法不能复活（「我喜欢猫」不该被「我不喜欢猫」拉回来）
            if negation_conflict(atom.content, str(row["content"] or "")):
                continue
            score = _similar(atom.content, str(row["content"] or ""))
            if score > best:
                best_id, best = int(row["id"]), score
        # 遗忘库的拉起阈值要比暂存区宽松：隔了很久的事，说法肯定不一样
        # （「养过一只叫小黑的狗」vs「养的那只狗叫小黑」）
        threshold = self.recover_threshold
        if not best_id or best < threshold:
            return 0

        now = time.time()
        try:
            await db.execute(
                "UPDATE atoms SET status = ?, expires_at = ?, "
                "reinforce_count = reinforce_count + 1, last_reinforce = ?, "
                "last_access = ?, "
                "metadata = json_set(COALESCE(metadata,'{}'), '$.recovered_at', ?) "
                "WHERE id = ?",
                (
                    AtomStatus.CANDIDATE.value,
                    now + self.staging_ttl_days * 86400.0,
                    now,
                    now,
                    now,
                    best_id,
                ),
            )
        except Exception as e:
            logger.warning(f"[human_like_mem] 拉起遗忘记忆失败: {e!r}")
            return 0
        logger.info(
            f"[human_like_mem] 同一件事又被提起(相似 {best:.2f})，从遗忘库拉起 #{best_id}: "
            f"{atom.content[:40]}"
        )
        return best_id

    def _resolve_level(self, atom: Atom) -> tuple[int, str]:
        """定档：外部（模型/主人）给过就以它为准，否则按规则推导。"""
        if not self.levels_enabled:
            return 3, "分级未开启"
        by = str(getattr(atom, "level_by", "") or "")
        cur = int(getattr(atom, "level", 0) or 0)
        if cur > 0 and by in ("llm", "owner"):
            return max(0, min(5, cur)), str(getattr(atom, "level_reason", "") or "外部给定")
        meta = getattr(atom, "emotion_meta", {}) or {}
        try:
            intensity = float(meta.get("intensity") or 0) if isinstance(meta, dict) else 0.0
        except (TypeError, ValueError):
            intensity = 0.0
        return levels.derive(
            importance=float(atom.importance or 0.5),
            nature=str(atom.nature or ""),
            mtype=str(atom.mtype or ""),
            subtype=str(atom.subtype or ""),
            emotion=str(getattr(atom, "emotion", "") or ""),
            emotion_intensity=intensity,
            content=str(atom.content or ""),
        )

    async def _seed_review(self, db, atom: Atom) -> None:
        """给普通记忆排一次「复习」活化（没有 spark 的那类）。"""
        if not self.review_enabled:
            return
        level = int(getattr(atom, "level", 0) or 0)
        if level <= 0:
            return
        cur = await db.execute(
            "SELECT 1 FROM activations WHERE atom_id = ?", (int(atom.atom_id),)
        )
        if await cur.fetchone():
            return  # 已经有活化（揪心的事），不排复习，别两套调度抢
        now = time.time()
        try:
            spark = float(self.config.get("review_spark", 0.32) or 0.32)
        except (TypeError, ValueError):
            spark = 0.32
        await db.execute(
            "INSERT OR IGNORE INTO activations "
            "(atom_id, kind, spark, hit_count, last_hit_at, followup, target, note, "
            " enabled, created_at, next_at, review, review_level) "
            "VALUES (?, 'cold', ?, 0, 0, 0, '', '复习', 1, ?, ?, 1, ?)",
            (int(atom.atom_id), spark, now, levels.next_review_at(level, now), level),
        )

    async def add_atoms(self, atoms: list[Atom], enable_dedup: bool = True) -> list[int]:
        """批量写原子。会做三件事：丢弃低价值、暂存区查重、定 TTL。"""
        if not atoms:
            return []
        kept: list[Atom] = []
        for atom in atoms:
            if self._should_drop(atom):
                logger.info(
                    f"[human_like_mem] 重要性 {atom.importance:.2f} 低于阈值，丢弃: {atom.content[:40]}"
                )
                continue
            kept.append(atom)
        if not kept:
            return []

        now = time.time()
        ids: list[int] = []
        async with self._connect() as db:
            for atom in kept:
                supersede_old = 0
                # 暂存区查重：同一件事换个说法别重复记
                if enable_dedup and self.staging_enabled:
                    hit = await self._find_similar(db, atom)
                    if hit:
                        hid, hscore, hconflict = hit
                        threshold = self.similar_threshold
                        mid = float(self.config.get("supersede_mid_threshold", 0.55) or 0.55)
                        if (not hconflict) and hscore >= threshold:
                            await self._reinforce(db, hid, atom.nature_conf or atom.classify_conf)
                            atom.atom_id = hid
                            ids.append(hid)
                            logger.info(
                                f"[human_like_mem] 暂存命中(相似 {hscore:.2f})，强化不新建: {atom.content[:30]}"
                            )
                            continue
                        if hconflict and hscore >= mid and self.supersede_enabled:
                            # 意思被推翻了（「我喜欢猫」→「我不喜欢猫」）：
                            # 新条入库，旧条不删，只标记「被谁取代」
                            supersede_old = hid
                    if not supersede_old:
                        # 暂存区没有 → 看看是不是遗忘库里躺着的旧事
                        recovered = await self._recover_from_archive(db, atom)
                        if recovered:
                            atom.atom_id = recovered
                            ids.append(recovered)
                            continue

                atom.partition_key = atom.partition_key or await self._resolve_partition(db, atom)
                if self.staging_enabled and atom.status == AtomStatus.CANDIDATE.value:
                    # 写入时就判一次能不能转正：
                    # 重要的事、陈述/承诺类、定性确定的，不该在暂存区干等着——
                    # 大部分话这辈子只说一次，等不到"被提第二遍"。
                    if self.should_promote(
                        mtype=str(atom.mtype or ""),
                        nature_conf=float(atom.nature_conf or 0),
                        importance=float(atom.importance or 0),
                        reinforce_count=0,
                        nature=str(atom.nature or ""),
                    ):
                        atom.status = AtomStatus.ACTIVE.value
                        atom.ttl_days = atom.compute_ttl()
                        logger.debug(
                            f"[human_like_mem] 入段即转正（{atom.mtype} "
                            f"重要性 {atom.importance:.2f}）：{atom.content[:30]}"
                        )
                    else:
                        atom.ttl_days = self.staging_ttl_days
                else:
                    atom.ttl_days = atom.compute_ttl()
                # 寿命倍率：人格插件觉得「怕被忘」时可以调大，忘得就慢
                try:
                    scale = float(self.config.get("ttl_scale", 1.0) or 1.0)
                except (TypeError, ValueError):
                    scale = 1.0
                if scale != 1.0 and atom.ttl_days:
                    atom.ttl_days = atom.ttl_days * max(0.2, min(5.0, scale))
                atom.expires_at = now + atom.ttl_days * 86400.0
                atom.create_time = atom.create_time or now
                atom.last_access = now

                # 分级：模型/主人给过就以它为准，没给就按重要度+类型推导
                level, level_reason = self._resolve_level(atom)
                atom.level = level
                atom.level_reason = level_reason

                cursor = await db.execute(
                    """
                    INSERT INTO atoms (
                        memory_id, content, layer, mtype, subtype, classify_conf,
                        nature, nature_conf, nature_source,
                        nature_reason, nature_evidence, nature_by, nature_ver, nature_meta,
                        who_id, who_name, person_ids,
                        said_at, context, source, with_owner, partition_key, topic,
                        privacy, evidence, recall_count, valence, arousal,
                        status, importance, create_time, last_access,
                        last_reinforce, reinforce_count, ttl_days, expires_at,
                        session_id, persona_id, metadata, emotion, emotion_conf, emotion_meta,
                        level, level_reason, level_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        atom.memory_id, atom.content, atom.layer, atom.mtype,
                        atom.subtype, atom.classify_conf, atom.nature,
                        atom.nature_conf, atom.nature_source,
                        atom.nature_reason, atom.nature_evidence,
                        atom.nature_by, atom.nature_ver,
                        json.dumps(
                            getattr(atom, "nature_meta", {}) or {},
                            ensure_ascii=False,
                        ), atom.who_id,
                        atom.who_name,
                        json.dumps(atom.person_ids or [], ensure_ascii=False),
                        atom.said_at,
                        json.dumps(atom.context or [], ensure_ascii=False),
                        atom.source, 1 if atom.with_owner else 0,
                        atom.partition_key, atom.topic, atom.privacy,
                        getattr(atom, "evidence", "") or "",
                        int(getattr(atom, "recall_count", 0) or 0),
                        float(getattr(atom, "valence", 0.0) or 0.0),
                        float(getattr(atom, "arousal", 0.0) or 0.0),
                        atom.status, atom.importance, atom.create_time,
                        atom.last_access, atom.last_reinforce,
                        atom.reinforce_count, atom.ttl_days, atom.expires_at,
                        atom.session_id, atom.persona_id,
                        json.dumps(atom.metadata, ensure_ascii=False),
                        str(getattr(atom, "emotion", "") or ""),
                        float(getattr(atom, "emotion_conf", 0.0) or 0.0),
                        json.dumps(
                            getattr(atom, "emotion_meta", {}) or {},
                            ensure_ascii=False,
                        ),
                        int(level), str(level_reason or ""),
                        str(getattr(atom, "level_by", "") or "rule"),
                    ),
                )
                aid = int(cursor.lastrowid)
                atom.atom_id = aid
                ids.append(aid)
                await db.execute(
                    "INSERT INTO atoms_fts(atom_id, content) VALUES (?, ?)",
                    (aid, atom.content),
                )
                if supersede_old:
                    # 旧说法留档：归档 + 指向新条，不删
                    await db.execute(
                        "UPDATE atoms SET status = ?, superseded_by = ?, superseded_at = ? "
                        "WHERE id = ?",
                        (AtomStatus.ARCHIVED.value, aid, now, int(supersede_old)),
                    )
                    logger.info(
                        f"[human_like_mem] 新旧冲突，旧记忆 #{supersede_old} 被 #{aid} 取代（保留留档）"
                    )
                # 复习：没有 spark 的普通记忆，按档位排下一次回访
                if self.review_enabled and atom.status == AtomStatus.ACTIVE.value:
                    try:
                        await self._seed_review(db, atom)
                    except Exception as e:
                        logger.debug(f"[human_like_mem] 排复习失败: {e!r}")
            await db.commit()
        return ids

    async def _find_similar(self, db, atom: Atom) -> tuple[int, float, bool] | None:
        """找相似的已有原子，返回 (id, 原始相似度, 是否否定冲突)。

        以前只在**暂存区**里找，结果「重复转正」这条路从没跑起来过——
        因为写入时常常直接转正了，它就不在暂存区了，下一句类似的话找不到它。
        现在 candidate 和 active 都找（只查最近 90 天，避免全库扫）。

        注意返回的是**原始相似度**（不看否定）：调用方要区分
        「同一件事」和「同一件事但反过来了」。
        """
        cursor = await db.execute(
            "SELECT id, content FROM atoms "
            "WHERE status IN (?, ?) AND session_id = ? AND create_time > ? "
            "AND COALESCE(superseded_by, 0) = 0 "
            "ORDER BY create_time DESC LIMIT 60",
            (
                AtomStatus.CANDIDATE.value,
                AtomStatus.ACTIVE.value,
                atom.session_id,
                time.time() - 90 * 86400.0,
            ),
        )
        rows = await cursor.fetchall()
        best_id, best = 0, 0.0
        best_row = None
        for row in rows:
            score = _similar(atom.content, row["content"], guard=False)
            if score > best:
                best_id, best = int(row["id"]), score
                best_row = row
        if best_id and best >= 0.45:
            conflict = negation_conflict(atom.content, str(best_row["content"] or ""))
            return best_id, best, conflict
        return None

    async def promote_candidates(self, limit: int = 300) -> int:
        """定时重判：扫一遍暂存区，够条件的转正。

        以前 candidate 只在两个时刻有转正机会：
          1. 刚写入时瞬判一次
          2. 被同一件事再次提起
        大部分话这辈子只说一次，所以会一直卡着干等到期（48 小时→待定）。
        维护循环里定期扫一遍就不会卡了。
        """
        now = time.time()
        promoted = 0
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT id, mtype, nature, nature_conf, importance, reinforce_count "
                "FROM atoms WHERE status = ? LIMIT ?",
                (AtomStatus.CANDIDATE.value, max(1, int(limit))),
            )
            rows = await cursor.fetchall()
            for r in rows:
                if not self.should_promote(
                    mtype=str(r["mtype"] or ""),
                    nature_conf=float(r["nature_conf"] or 0),
                    importance=float(r["importance"] or 0),
                    reinforce_count=int(r["reinforce_count"] or 0),
                    nature=str(r["nature"] or ""),
                ):
                    continue
                from .models import BASE_TTL

                base = BASE_TTL.get(str(r["mtype"] or "unknown"), 30)
                imp = float(r["importance"] or 0.5)
                ttl = max(1.0, base * (0.5 + imp))
                await db.execute(
                    "UPDATE atoms SET status = ?, ttl_days = ?, expires_at = ? WHERE id = ?",
                    (AtomStatus.ACTIVE.value, ttl, now + ttl * 86400.0, int(r["id"])),
                )
                promoted += 1
            if promoted:
                await db.commit()
        if promoted:
            logger.info(f"[human_like_mem] 定时重判：{promoted} 条暂存转正")
        return promoted

    async def _reinforce(self, db, atom_id: int, new_conf: float = 0.0) -> None:
        """强化一条原子；够条件就转正。"""
        now = time.time()
        cursor = await db.execute(
            "SELECT reinforce_count, mtype, importance, "
            "status, nature, nature_conf FROM atoms WHERE id = ?",
            (atom_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return
        count = int(row["reinforce_count"] or 0) + 1
        conf = float(row["nature_conf"] or 0)
        if new_conf:
            conf = conf * 0.7 + new_conf * 0.3
        status = str(row["status"] or "")
        nature = str(row["nature"] or "")
        if status == AtomStatus.CANDIDATE.value:
            promote = self.should_promote(
                mtype=str(row["mtype"] or ""),
                nature_conf=conf,
                importance=float(row["importance"] or 0),
                reinforce_count=count,
                nature=nature,
            )
            if promote:
                status = AtomStatus.ACTIVE.value
                logger.info(
                    f"[human_like_mem] 暂存转正(次数 {count}, 置信 {conf:.2f}, "
                    f"类型 {row['mtype']}, 重要性 {row['importance']:.2f})"
                )
        if status == AtomStatus.CANDIDATE.value:
            ttl = self.staging_ttl_days
        else:
            from .models import BASE_TTL

            base = BASE_TTL.get(str(row["mtype"] or "unknown"), 30)
            imp = float(row["importance"] or 0.5)
            ttl = max(1.0, base * (0.5 + imp) * (1 + min(0.5, count * 0.1)))
        await db.execute(
            "UPDATE atoms SET reinforce_count = ?, nature_conf = ?, status = ?, "
            "ttl_days = ?, expires_at = ?, last_reinforce = ? WHERE id = ?",
            (count, conf, status, ttl, now + ttl * 86400.0, now, atom_id),
        )

    # ---------- 读：检索 ----------

    async def search_atoms(
        self,
        query: str,
        limit: int = 5,
        session_id: str | None = None,
    ) -> list[Atom]:
        """找跟查询最相关的记忆。

        两路召回：
          关键词路：带权检索词（停用词过滤 + 同义词扩展）LIKE 粗筛 → 打分
          语义路  ：查询向量 vs 已建好的原子向量（没索引就自动跳过）
        两路归一后加权合并，再去重取前 N。
        """
        from .retrieval import extract_terms, rerank, score_content
        from .semantic import hybrid_rank

        terms = extract_terms(query)
        if not terms:
            return []

        # ---------- 关键词路 ----------
        words = [t for t, _ in terms]
        conds = " OR ".join("content LIKE ?" for _ in words)
        sql = (
            "SELECT * FROM atoms "
            f"WHERE status IN ('active','candidate','dormant') AND ({conds}) "
            "ORDER BY last_access DESC LIMIT ?"
        )
        params: list[Any] = [f"%{w}%" for w in words] + [max(30, limit * 10)]
        kw_scores: dict[int, float] = {}
        candidates: dict[int, Atom] = {}
        try:
            async with self._connect() as db:
                cursor = await db.execute(sql, params)
                rows = await cursor.fetchall()
            for row in rows:
                atom = self._row_to_atom(row)
                s, hits, max_w = score_content(atom.content, terms)
                if hits == 0 or max_w < 0.8:
                    continue
                if atom.status == AtomStatus.DORMANT.value:
                    s *= 0.3
                elif atom.status == AtomStatus.CANDIDATE.value:
                    s *= float(self.config.get("staging_recall_penalty", 0.5) or 0.5)
                s *= max(0.1, float(atom.importance or 0.5))
                rel = str((atom.metadata or {}).get("relevance") or "")
                if rel == "unrelated":
                    s *= 0.25
                elif rel == "direct":
                    s *= 1.3
                elif rel == "mention":
                    s *= 1.1
                kw_scores[atom.atom_id] = s
                candidates[atom.atom_id] = atom
        except Exception as e:
            logger.warning(f"[human_like_mem] 关键词检索失败: {e!r}")

        # ---------- 语义路 ----------
        vec_scores: dict[int, float] = {}
        if self.vector_index is not None and self.embedding_client is not None:
            try:
                qvec = await self.embedding_client.embed(query)
                if qvec:
                    for aid, sim in self.vector_index.search(qvec, top_k=max(20, limit * 6)):
                        vec_scores[int(aid)] = float(sim)
            except Exception as e:
                logger.debug(f"[human_like_mem] 语义检索失败: {e!r}")

        # 语义召回里有关键词没覆盖到的，补查出来
        extra_ids = [aid for aid in vec_scores if aid not in candidates]
        if extra_ids:
            try:
                ph = ",".join("?" * len(extra_ids))
                async with self._connect() as db:
                    cursor = await db.execute(
                        f"SELECT * FROM atoms WHERE id IN ({ph}) "
                        "AND status IN ('active','candidate','dormant')",
                        extra_ids,
                    )
                    for row in await cursor.fetchall():
                        atom = self._row_to_atom(row)
                        candidates[atom.atom_id] = atom
            except Exception as e:
                logger.debug(f"[human_like_mem] 补查语义候选失败: {e!r}")

        if not candidates:
            return []

        # ---------- 合并 ----------
        if vec_scores:
            ranked = hybrid_rank(kw_scores, vec_scores)
            ordered = [candidates[aid] for aid, _ in ranked if aid in candidates]
        else:
            ordered = list(candidates.values())

        # 最后按内容去重（同一件事的多个说法只留一条）。
        # 有语义路参与时不再卡「强词」——语义召回的句子本来就不含查询原词。
        has_vector = bool(vec_scores)
        return rerank(
            ordered,
            query,
            dormant_penalty=0.3,
            candidate_penalty=float(self.config.get("staging_recall_penalty", 0.5) or 0.5),
            limit=limit,
            min_weight=0.0 if has_vector else 0.8,
        )

    async def hot_atoms(
        self,
        query: str = "",
        hours: float = 48,
        limit: int = 3,
    ) -> list[Atom]:
        """热记忆：最近动过的正式记忆；有查询时按相关性挑，而不是单纯按时间。"""
        from .retrieval import extract_terms, rerank

        cutoff = time.time() - hours * 3600.0
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM atoms WHERE status = ? AND last_access >= ? "
                "ORDER BY last_access DESC LIMIT ?",
                (AtomStatus.ACTIVE.value, cutoff, max(10, limit * 6)),
            )
            rows = await cursor.fetchall()
        if not rows:
            return []
        atoms = [self._row_to_atom(r) for r in rows]

        q = str(query or "").strip()
        if q and extract_terms(q):
            picked = rerank(atoms, q, dormant_penalty=0.3, candidate_penalty=0.5, limit=limit)
            if picked:
                return picked
        # 没有查询或没匹配上：退回「最近动过的」
        return atoms[:limit]

    async def recent_atoms(self, hours: float = 48, limit: int = 3) -> list[Atom]:
        """最近动过的正式记忆（不带查询时的简易版）。"""
        return await self.hot_atoms(query="", hours=hours, limit=limit)

    async def recent_atoms(self, hours: float = 48, limit: int = 3) -> list[Atom]:
        """最近动过的正式记忆（热记忆）。"""
        cutoff = time.time() - hours * 3600.0
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM atoms WHERE status = ? AND last_access >= ? "
                "ORDER BY last_access DESC LIMIT ?",
                (AtomStatus.ACTIVE.value, cutoff, max(1, limit)),
            )
            rows = await cursor.fetchall()
        return [self._row_to_atom(r) for r in rows]

    # ---------- 回溯比对 ----------

    @staticmethod
    def _fragments(text: str, max_pieces: int = 6) -> list[str]:
        s = str(text or "").strip()
        out: list[str] = []
        for i in range(max(0, len(s) - 1)):
            piece = s[i : i + 2]
            if len(piece) == 2 and piece.strip() and piece not in out:
                out.append(piece)
            if len(out) >= max_pieces:
                break
        return out

    async def find_related_history(
        self, who_id: str, text: str, days: float = 30, limit: int = 3
    ) -> list[dict]:
        """这个人以前说过类似的话吗？返回当时的性质判断。"""
        frags = self._fragments(text)
        if not who_id or not frags:
            return []
        cutoff = time.time() - max(1.0, days) * 86400.0
        conds = " OR ".join("content LIKE ?" for _ in frags)
        sql = (
            "SELECT id, content, nature, nature_conf, mtype FROM atoms "
            f"WHERE who_id = ? AND create_time >= ? AND nature != '' AND ({conds}) "
            "ORDER BY create_time DESC LIMIT ?"
        )
        params: list[Any] = [who_id, cutoff, *[f"%{f}%" for f in frags], limit]
        try:
            async with self._connect() as db:
                cursor = await db.execute(sql, params)
                rows = await cursor.fetchall()
        except Exception as e:
            logger.debug(f"[human_like_mem] 查历史失败: {e!r}")
            return []
        return [
            {
                "id": int(r["id"]),
                "content": str(r["content"] or "")[:80],
                "nature": str(r["nature"] or ""),
                "nature_conf": float(r["nature_conf"] or 0),
                "mtype": str(r["mtype"] or ""),
            }
            for r in rows
        ]

    # ---------- 生命周期 ----------

    async def expire_stale(self) -> dict[str, int]:
        """生命周期推进。

        - 暂存到期没定性 → 待定（dormant）
        - 正式记忆到期      → 沉入遗忘库（archived），不检索，但会被再次提起唤醒
        """
        now = time.time()
        keep = self.dormant_keep_days
        archive_keep = self.archive_keep_days
        async with self._connect() as db:
            c1 = await db.execute(
                "UPDATE atoms SET status = ?, expires_at = ? WHERE status = ? AND expires_at < ?",
                (AtomStatus.DORMANT.value, now + keep * 86400.0,
                 AtomStatus.CANDIDATE.value, now),
            )
            # 正式记忆到期 → 遗忘库，给一个新的「彻底删掉」的期限
            c2 = await db.execute(
                "UPDATE atoms SET status = ?, expires_at = ?, "
                "metadata = json_set(COALESCE(metadata,'{}'), '$.archived_at', ?) "
                "WHERE status = ? AND expires_at < ?",
                (AtomStatus.ARCHIVED.value, now + archive_keep * 86400.0,
                 now, AtomStatus.ACTIVE.value, now),
            )
            await db.commit()
            n1, n2 = c1.rowcount, c2.rowcount
        if n1:
            logger.info(f"[human_like_mem] {n1} 条暂存转待定（{keep:.0f} 天后删）")
        if n2:
            logger.info(f"[human_like_mem] {n2} 条正式记忆沉入遗忘库（{archive_keep:.0f} 天后真删）")
        return {"dormant": n1, "archived": n2}

    @property
    def archive_keep_days(self) -> float:
        """遗忘库保留多少天（之后彻底删掉）。"""
        raw = self.config.get("archive_keep_days", 180)
        return 180.0 if raw is None else float(raw)

    @property
    def recover_threshold(self) -> float:
        """遗忘库拉起阈值。比暂存区查重宽松：隔了很久的说法差别大。"""
        raw = self.config.get("recover_similarity_threshold", 0.62)
        return 0.62 if raw is None else float(raw)

    async def purge_archived(self) -> int:
        """遗忘库放太久的，彻底删掉。"""
        now = time.time()
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT id FROM atoms WHERE status = ? AND expires_at < ?",
                (AtomStatus.ARCHIVED.value, now),
            )
            rows = await cursor.fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                ph = ",".join("?" * len(ids))
                await db.execute(f"DELETE FROM atoms_fts WHERE atom_id IN ({ph})", ids)
                await db.execute(f"DELETE FROM atoms WHERE id IN ({ph})", ids)
                # 向量表可能没建（没开语义检索时不存在）
                try:
                    await db.execute(f"DELETE FROM atom_vectors WHERE atom_id IN ({ph})", ids)
                except Exception:
                    pass
                await db.commit()
        if ids:
            logger.info(f"[human_like_mem] 遗忘库清理 {len(ids)} 条")
        return len(ids)

    async def purge_dormant(self) -> int:
        """待定超过保留期 → 真删。"""
        now = time.time()
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT id FROM atoms WHERE status = ? AND expires_at < ?",
                (AtomStatus.DORMANT.value, now),
            )
            rows = await cursor.fetchall()
            ids = [int(r["id"]) for r in rows]
            if ids:
                ph = ",".join("?" * len(ids))
                await db.execute(f"DELETE FROM atoms_fts WHERE atom_id IN ({ph})", ids)
                await db.execute(f"DELETE FROM atoms WHERE id IN ({ph})", ids)
                await db.commit()
        if ids:
            logger.info(f"[human_like_mem] 清理 {len(ids)} 条待定原子")
        return len(ids)

    # ---------- 问主人 ----------

    async def find_pending_asks(self, limit: int = 5) -> list[Atom]:
        try:
            async with self._connect() as db:
                cursor = await db.execute(
                    "SELECT * FROM atoms WHERE json_extract(metadata, '$.ask_owner') = 1 "
                    "AND COALESCE(json_extract(metadata, '$.asked_owner'), 0) = 0 "
                    "AND status IN ('candidate','active') "
                    "ORDER BY create_time DESC LIMIT ?",
                    (limit,),
                )
                rows = await cursor.fetchall()
        except Exception as e:
            logger.warning(f"[human_like_mem] 查待问失败: {e!r}")
            return []
        return [self._row_to_atom(r) for r in rows]

    async def mark_asked(self, ids: list[int]) -> int:
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        async with self._connect() as db:
            await db.execute(
                f"UPDATE atoms SET metadata = json_set(metadata, '$.asked_owner', 1) "
                f"WHERE id IN ({ph})",
                ids,
            )
            await db.commit()
        return len(ids)

    # ---------- 红线 ----------

    async def sensitive_memory_ids(self, limit: int = 500) -> set[int]:
        """标了「私密性」的记忆 id（红线第二档）。"""
        try:
            async with self._connect() as db:
                cursor = await db.execute(
                    "SELECT DISTINCT memory_id FROM atoms "
                    "WHERE privacy = ? AND memory_id > 0 LIMIT ?",
                    ("sensitive", limit),
                )
                rows = await cursor.fetchall()
            return {int(r["memory_id"]) for r in rows if r["memory_id"]}
        except Exception as e:
            logger.debug(f"[human_like_mem] 查私密失败: {e!r}")
            return set()

    # ---------- 纠正 ----------

    async def update_nature(
        self,
        atom_id: int,
        nature: str,
        *,
        reason: str = "",
        changed_by: str = "owner",
    ) -> bool:
        """改判一条原子的性质，并把旧值记进历史。

        旧实现直接覆盖，改错了没法回看。现在先读旧值、写历史、再更新。
        """
        now = time.time()
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT nature, nature_reason, nature_ver FROM atoms WHERE id = ?",
                (atom_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            old_nature = str(row["nature"] or "")
            old_reason = str(row["nature_reason"] or "")
            old_ver = int(row["nature_ver"] or 0)

            # 历史留档（性质没变就不留，免得刷一堆空记录）
            if old_nature != nature or old_reason != reason:
                await db.execute(
                    "INSERT INTO atom_nature_history"
                    "(atom_id, old_nature, old_reason, new_nature, new_reason, "
                    "changed_by, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (atom_id, old_nature, old_reason, nature, reason, changed_by, now),
                )

            cursor = await db.execute(
                "UPDATE atoms SET nature = ?, nature_conf = 1.0, nature_source = 'owner', "
                "nature_reason = ?, nature_by = ?, nature_ver = ? WHERE id = ?",
                (nature, reason or f"主人改判为「{nature}」", changed_by, old_ver + 1, atom_id),
            )
            await db.commit()
            return cursor.rowcount > 0

    # ---------- 情绪 ----------

    async def emotion_lib_all(self) -> list[dict]:
        """情绪库全量（按基本情绪分组）。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT * FROM emotion_lib WHERE enabled=1 ORDER BY parent, code"
            )
            return [dict(r) for r in await cur.fetchall()]

    async def set_affect(self, atom_id: int, valence: float, arousal: float) -> bool:
        """写情绪二维数值（类别为准，数值跟着类别走）。"""
        try:
            v = max(-1.0, min(1.0, float(valence)))
            a = max(0.0, min(1.0, float(arousal)))
        except (TypeError, ValueError):
            return False
        async with self._connect() as db:
            cur = await db.execute(
                "UPDATE atoms SET valence = ?, arousal = ? WHERE id = ?",
                (v, a, int(atom_id)),
            )
            await db.commit()
            return cur.rowcount > 0
    async def append_person_note(
        self, person_key: str, text: str, *, source: str = ""
    ) -> bool:
        """把一条「关于某人的知识」并进人物卡备注（去重）。"""
        key = str(person_key or "").strip()
        note = str(text or "").strip()
        if not key or not note:
            return False
        card = await self.get_person_card(key)
        if card is None:
            await self.upsert_person_card(key, notes=note[:500], source=source)
            return True
        old = str(card.get("notes") or "")
        if note[:60] in old:
            return False
        merged = (old + "\n" + note).strip() if old else note
        await self.upsert_person_card(key, notes=merged[:800], source=source)
        return True

    async def merge_nature_meta(self, atom_id: int, patch: dict) -> bool:
        """往 nature_meta 里合并一小块（比如定性时归纳的 digest）。"""
        if not patch:
            return False
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT nature_meta FROM atoms WHERE id = ?", (int(atom_id),)
            )
            row = await cur.fetchone()
            if row is None:
                return False
            try:
                meta = json.loads(row["nature_meta"] or "{}")
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            meta.update(patch)
            await db.execute(
                "UPDATE atoms SET nature_meta = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), int(atom_id)),
            )
            await db.commit()
        return True

    async def set_emotion(
        self, atom_id: int, emotion: str, conf: float, meta: dict | None = None
    ) -> bool:
        """写一条原子的情绪。"""
        async with self._connect() as db:
            cur = await db.execute(
                "UPDATE atoms SET emotion=?, emotion_conf=?, emotion_meta=? WHERE id=?",
                (
                    str(emotion or ""),
                    float(conf or 0),
                    json.dumps(meta or {}, ensure_ascii=False),
                    int(atom_id),
                ),
            )
            await db.commit()
            return cur.rowcount > 0

    async def emotion_stats(self) -> list[dict]:
        """情绪分布。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT e.code, e.name, COUNT(a.id) n FROM emotion_lib e "
                "LEFT JOIN atoms a ON a.emotion = e.code "
                "GROUP BY e.code HAVING n > 0 ORDER BY n DESC"
            )
            return [
                {"code": r["code"], "name": r["name"], "n": int(r["n"] or 0)}
                for r in await cur.fetchall()
            ]

    # ---------- 定性兜底队列 ----------

    async def queue_classify(self, atom_id: int, kind: str = "both") -> None:
        """规则拿不准的原子入队，等模型判（同一个原子不重复排队）。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT id FROM classify_queue WHERE atom_id=? AND done=0", (int(atom_id),)
            )
            if await cur.fetchone() is not None:
                return
            await db.execute(
                "INSERT INTO classify_queue(atom_id, kind, created_at) VALUES (?, ?, ?)",
                (int(atom_id), str(kind or "both"), time.time()),
            )
            await db.commit()

    async def next_classify_batch(self, limit: int = 10) -> list[dict]:
        """取一批待判的原子（带正文）。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT q.id AS qid, q.atom_id AS aid, q.kind, a.content, "
                "a.nature, a.emotion, a.who_name "
                "FROM classify_queue q JOIN atoms a ON a.id = q.atom_id "
                "WHERE q.done = 0 ORDER BY q.id ASC LIMIT ?",
                (max(1, int(limit)),),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def finish_classify(self, qid: int, ok: bool, result: str = "") -> None:
        async with self._connect() as db:
            if ok:
                await db.execute(
                    "UPDATE classify_queue SET done=1, result=? WHERE id=?",
                    (str(result or "")[:400], int(qid)),
                )
            else:
                await db.execute(
                    "UPDATE classify_queue SET tries = tries + 1, "
                    "done = CASE WHEN tries + 1 >= 3 THEN -1 ELSE 0 END, result=? WHERE id=?",
                    (str(result or "")[:400], int(qid)),
                )
            await db.commit()

    async def random_atoms(self, n: int = 10) -> list[Atom]:
        """随机抽几条（睡眠重判用）。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT * FROM atoms WHERE status IN ('active','candidate') "
                "ORDER BY RANDOM() LIMIT ?",
                (max(1, int(n)),),
            )
            return [self._row_to_atom(r) for r in await cur.fetchall()]

    async def update_atom_fields(
        self,
        atom_id: int,
        *,
        content: str | None = None,
        importance: float | None = None,
        who_name: str | None = None,
        status: str | None = None,
    ) -> bool:
        """面板手动改一条记忆（内容/重要性/说话人/状态），索引一起更新。"""
        sets: list[str] = []
        params: list = []
        new_content: str | None = None
        if content is not None:
            c = str(content).strip()
            if c:
                new_content = c
                sets.append("content = ?")
                params.append(c)
        if importance is not None:
            try:
                imp = max(0.0, min(1.0, float(importance)))
                sets.append("importance = ?")
                params.append(imp)
            except (TypeError, ValueError):
                pass
        if who_name is not None:
            sets.append("who_name = ?")
            params.append(str(who_name).strip()[:40])
        if status is not None and status in (
            AtomStatus.ACTIVE.value,
            AtomStatus.CANDIDATE.value,
            AtomStatus.DORMANT.value,
            AtomStatus.ARCHIVED.value,
        ):
            sets.append("status = ?")
            params.append(status)
        if not sets:
            return False
        async with self._connect() as db:
            cur = await db.execute(
                f"UPDATE atoms SET {', '.join(sets)} WHERE id = ?",
                list(params) + [int(atom_id)],
            )
            ok = cur.rowcount > 0
            if new_content:
                cur2 = await db.execute(
                    "UPDATE atoms_fts SET content = ? WHERE atom_id = ?",
                    (new_content, int(atom_id)),
                )
                if cur2.rowcount == 0:
                    await db.execute(
                        "INSERT INTO atoms_fts(atom_id, content) VALUES (?, ?)",
                        (int(atom_id), new_content),
                    )
            await db.commit()
        return ok

    async def delete_atom(self, atom_id: int) -> bool:
        """真删一条记忆：索引、向量、活化一起清掉。"""
        aid = int(atom_id)
        async with self._connect() as db:
            cur = await db.execute("SELECT id FROM atoms WHERE id = ?", (aid,))
            if await cur.fetchone() is None:
                return False
            await db.execute("DELETE FROM atoms_fts WHERE atom_id = ?", (aid,))
            for table in ("atom_vectors", "activations"):
                try:
                    await db.execute(f"DELETE FROM {table} WHERE atom_id = ?", (aid,))
                except Exception:
                    pass
            await db.execute("DELETE FROM atoms WHERE id = ?", (aid,))
            await db.commit()
        return True

    async def nature_history(self, atom_id: int, limit: int = 20) -> list[dict]:
        """一条原子的改判历史，最近的在前面。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT old_nature, old_reason, new_nature, new_reason, "
                "changed_by, changed_at FROM atom_nature_history "
                "WHERE atom_id = ? ORDER BY changed_at DESC LIMIT ?",
                (atom_id, max(1, limit)),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def get_atom(self, atom_id: int) -> Atom | None:
        async with self._connect() as db:
            cursor = await db.execute("SELECT * FROM atoms WHERE id = ?", (atom_id,))
            row = await cursor.fetchone()
        return self._row_to_atom(row) if row else None

    async def all_atoms(self, limit: int = 5000) -> list[Atom]:
        """按 id 倒序取一批（维护工具用，比如重判情绪）。"""
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM atoms ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            )
            rows = await cursor.fetchall()
        return [self._row_to_atom(r) for r in rows]

    async def load_inject_cursor(self, session_id: str) -> list[int]:
        """上次贴过的原子 id 列表（跨轮去重用）。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT last_atom_ids FROM inject_cursor WHERE session_id = ?",
                (str(session_id or ""),),
            )
            row = await cur.fetchone()
        if not row:
            return []
        try:
            raw = json.loads(row[0] or "[]")
        except Exception:
            return []
        out: list[int] = []
        for x in raw if isinstance(raw, list) else []:
            try:
                out.append(int(x))
            except (TypeError, ValueError):
                continue
        return out

    async def save_inject_cursor(
        self, session_id: str, atom_ids: list[int], keep: int = 20
    ) -> None:
        ids = [int(x) for x in (atom_ids or [])][-max(1, int(keep or 20)):]
        async with self._connect() as db:
            await db.execute(
                "INSERT INTO inject_cursor(session_id, last_atom_ids, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
                "last_atom_ids = excluded.last_atom_ids, updated_at = excluded.updated_at",
                (str(session_id or ""), json.dumps(ids), time.time()),
            )
            await db.commit()

    async def mark_injected(self, atom_ids: list[int], at: float | None = None) -> None:
        """标记这些原子刚被贴进过上下文。"""
        ids = [int(x) for x in (atom_ids or []) if x]
        if not ids:
            return
        now = time.time() if at is None else float(at)
        async with self._connect() as db:
            await db.executemany(
                "UPDATE atoms SET last_injected_at = ? WHERE id = ?",
                [(now, i) for i in ids],
            )
            await db.commit()

    async def recent_injected_ids(
        self, session_id: str, cooldown_hours: float, now: float | None = None
    ) -> set[int]:
        """冷却期内刚贴过的原子 id。"""
        now = time.time() if now is None else float(now)
        cutoff = now - max(0.0, float(cooldown_hours or 0)) * 3600.0
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT id FROM atoms WHERE last_injected_at > ? AND session_id = ?",
                (cutoff, str(session_id or "")),
            )
            rows = await cur.fetchall()
        return {int(r[0]) for r in rows}

    async def set_level(
        self, atom_id: int, level: int, *, by: str = "owner", reason: str = ""
    ) -> bool:
        """人工/模型定档：写 level 与 level_by，之后不再被规则覆盖。"""
        try:
            lv = max(0, min(5, int(level)))
        except (TypeError, ValueError):
            return False
        async with self._connect() as db:
            cur = await db.execute(
                "UPDATE atoms SET level = ?, level_by = ?, level_reason = ? WHERE id = ?",
                (lv, str(by or "owner"), str(reason or ""), int(atom_id)),
            )
            await db.commit()
            return bool(cur.rowcount)

    # ---------- 知识库 ----------

    async def add_knowledge(
        self,
        content: str,
        *,
        category: str = "common",
        subject: str = "",
        source: str = "",
        confidence: float = 0.7,
    ) -> int:
        """记一条知识（学科 / 某人的习惯性格 / 常识 / 技能）。"""
        text = str(content or "").strip()
        if not text:
            return 0
        try:
            conf = max(0.0, min(1.0, float(confidence or 0.7)))
        except (TypeError, ValueError):
            conf = 0.7
        async with self._connect() as db:
            cur = await db.execute(
                "INSERT INTO knowledge(category, subject, content, source, confidence, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(category or "common")[:20],
                    str(subject or "")[:40],
                    text[:500],
                    str(source or "")[:40],
                    conf,
                    time.time(),
                ),
            )
            await db.commit()
            return int(cur.lastrowid or 0)

    async def search_knowledge(self, query: str, limit: int = 2) -> list[dict]:
        """按关键词找知识；找不到就退最近用过的。"""
        q = str(query or "").strip()
        words = [w for w in re.split(r"[\s，,。.；;！!？?、]+", q) if len(w) >= 2][:6]
        rows: list[dict] = []
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            if words:
                conds = " OR ".join(
                    "(content LIKE ? OR subject LIKE ?)" for _ in words
                )
                params: list[Any] = []
                for w in words:
                    params.extend([f"%{w}%", f"%{w}%"])
                cur = await db.execute(
                    f"SELECT * FROM knowledge WHERE {conds} "
                    "ORDER BY use_count DESC, created_at DESC LIMIT ?",
                    (*params, max(1, int(limit))),
                )
                rows = [dict(r) for r in await cur.fetchall()]
            if not words:
                cur = await db.execute(
                    "SELECT * FROM knowledge ORDER BY use_count DESC, created_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                )
                rows = [dict(r) for r in await cur.fetchall()]
        return rows

    async def touch_knowledge(self, ids: list[int]) -> None:
        ids = [int(x) for x in (ids or []) if x]
        if not ids:
            return
        async with self._connect() as db:
            await db.executemany(
                "UPDATE knowledge SET use_count = use_count + 1, last_used_at = ? WHERE id = ?",
                [(time.time(), i) for i in ids],
            )
            await db.commit()

    async def bump_knowledge_mention(self, ids: list[int]) -> None:
        """这东西又在聊天里出现了：频率 +1（跟「注入过」分开记）。"""
        ids = [int(x) for x in (ids or []) if x]
        if not ids:
            return
        async with self._connect() as db:
            await db.executemany(
                "UPDATE knowledge SET mention_count = mention_count + 1, "
                "last_mention_at = ? WHERE id = ?",
                [(time.time(), i) for i in ids],
            )
            await db.commit()

    async def knowledge_needing_study(
        self, *, min_mention: int = 3, max_conf: float = 0.65, limit: int = 5
    ) -> list[dict]:
        """反复出现、但还没弄明白的概念（频率够高 + 把握不够）。"""
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM knowledge WHERE mention_count >= ? AND confidence <= ? "
                "ORDER BY mention_count DESC, last_mention_at DESC LIMIT ?",
                (max(1, int(min_mention)), float(max_conf), max(1, int(limit))),
            )
            return [dict(r) for r in await cur.fetchall()]

    async def set_knowledge_confidence(
        self, knowledge_id: int, confidence: float, *, depth: int | None = None
    ) -> None:
        """学完/学深了：把握提高，深度 +1。"""
        try:
            conf = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            conf = 0.7
        async with self._connect() as db:
            if depth is None:
                await db.execute(
                    "UPDATE knowledge SET confidence = ? WHERE id = ?",
                    (conf, int(knowledge_id)),
                )
            else:
                await db.execute(
                    "UPDATE knowledge SET confidence = ?, depth = ? WHERE id = ?",
                    (conf, int(depth), int(knowledge_id)),
                )
            await db.commit()

    async def recent_knowledge(self, limit: int = 5) -> list[dict]:
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM knowledge ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            )
            return [dict(r) for r in await cur.fetchall()]

    async def knowledge_count(self) -> int:
        async with self._connect() as db:
            cur = await db.execute("SELECT COUNT(*) FROM knowledge")
            row = await cur.fetchone()
        try:
            return int((row or [0])[0] or 0)
        except (TypeError, IndexError, ValueError):
            return 0

    async def delete_knowledge(self, knowledge_id: int) -> bool:
        async with self._connect() as db:
            cur = await db.execute(
                "DELETE FROM knowledge WHERE id = ?", (int(knowledge_id),)
            )
            await db.commit()
            return bool(cur.rowcount)

    # ---------- 我不知道 ----------

    async def record_unknown(
        self,
        topic: str,
        *,
        source: str = "asked",
        note: str = "",
        confidence: float = 0.0,
        missing: str = "",
        judge: str = "",
    ) -> int:
        """记一笔「这个我不知道」；同一个话题再问就累加次数，并更新最新判定。"""
        t = str(topic or "").strip()[:80]
        if not t:
            return 0
        now = time.time()
        try:
            conf = max(0.0, min(1.0, float(confidence or 0)))
        except (TypeError, ValueError):
            conf = 0.0
        async with self._connect() as db:
            await db.execute(
                "INSERT INTO unknowns(topic, asked_count, source, status, note, "
                "confidence, missing, judge, created_at, last_asked_at) "
                "VALUES (?, 1, ?, 'open', ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(topic) DO UPDATE SET asked_count = asked_count + 1, "
                "last_asked_at = excluded.last_asked_at, source = excluded.source, "
                "status = 'open', resolved_at = 0, note = excluded.note, "
                "confidence = excluded.confidence, missing = excluded.missing, "
                "judge = excluded.judge",
                (
                    t,
                    str(source or "")[:20],
                    str(note or "")[:200],
                    conf,
                    str(missing or "")[:200],
                    str(judge or "")[:20],
                    now,
                    now,
                ),
            )
            await db.commit()
            cur = await db.execute("SELECT id FROM unknowns WHERE topic = ?", (t,))
            row = await cur.fetchone()
        return int((row or [0])[0] or 0)

    async def list_unknowns(self, *, status: str = "open", limit: int = 20) -> list[dict]:
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            if status:
                cur = await db.execute(
                    "SELECT * FROM unknowns WHERE status = ? "
                    "ORDER BY asked_count DESC, last_asked_at DESC LIMIT ?",
                    (str(status), max(1, int(limit))),
                )
            else:
                cur = await db.execute(
                    "SELECT * FROM unknowns ORDER BY asked_count DESC, "
                    "last_asked_at DESC LIMIT ?",
                    (max(1, int(limit)),),
                )
            return [dict(r) for r in await cur.fetchall()]

    async def resolve_unknown(self, topic: str) -> bool:
        t = str(topic or "").strip()[:80]
        if not t:
            return False
        async with self._connect() as db:
            cur = await db.execute(
                "UPDATE unknowns SET status = 'resolved', resolved_at = ? "
                "WHERE topic = ? AND status = 'open'",
                (time.time(), t),
            )
            await db.commit()
            return bool(cur.rowcount)

    async def unknown_count(self, status: str = "open") -> int:
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT COUNT(*) FROM unknowns WHERE status = ?", (str(status),)
            )
            row = await cur.fetchone()
        return int((row or [0])[0] or 0)

    async def delete_unknown(self, topic: str) -> bool:
        async with self._connect() as db:
            cur = await db.execute(
                "DELETE FROM unknowns WHERE topic = ?", (str(topic or "").strip()[:80],)
            )
            await db.commit()
            return bool(cur.rowcount)

    # ---------- 人物卡（称呼 / 身份 / 习惯） ----------

    @staticmethod
    def _aliases_of(raw: Any) -> list[dict]:
        try:
            data = json.loads(raw or "[]")
        except Exception:
            return []
        out: list[dict] = []
        if isinstance(data, list):
            for it in data:
                if isinstance(it, str) and it.strip():
                    out.append({"text": it.strip(), "kind": "外号"})
                elif isinstance(it, dict) and str(it.get("text") or "").strip():
                    out.append(
                        {
                            "text": str(it["text"]).strip()[:20],
                            "kind": str(it.get("kind") or "外号")[:10],
                        }
                    )
        return out

    async def upsert_person_card(
        self,
        person_key: str,
        *,
        name: str = "",
        aliases: list | None = None,
        relation: str | None = None,
        habits: dict | None = None,
        notes: str | None = None,
        source: str = "",
    ) -> str:
        """建/更新一张人物卡。aliases 和 habits 是合并，不是覆盖。"""
        key = str(person_key or "").strip()
        if not key:
            return ""
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM person_cards WHERE person_key = ?", (key,)
            )
            row = await cur.fetchone()
            if row:
                old_aliases = self._aliases_of(row["aliases"])
                try:
                    old_habits = json.loads(row["habits"] or "{}")
                except Exception:
                    old_habits = {}
                if not isinstance(old_habits, dict):
                    old_habits = {}
            else:
                old_aliases = []
                old_habits = {}

            merged_aliases = {a["text"]: a for a in old_aliases}
            for it in aliases or []:
                if isinstance(it, str) and it.strip():
                    merged_aliases[it.strip()] = {"text": it.strip()[:20], "kind": "外号"}
                elif isinstance(it, dict) and str(it.get("text") or "").strip():
                    t = str(it["text"]).strip()[:20]
                    merged_aliases[t] = {"text": t, "kind": str(it.get("kind") or "外号")[:10]}
            merged_habits = dict(old_habits)
            for k, v in (habits or {}).items():
                if str(v or "").strip():
                    merged_habits[str(k)[:16]] = str(v).strip()[:200]

            new_name = str(name or key).strip()[:40]
            new_relation = (
                str(relation).strip()[:40]
                if relation is not None
                else (str(row["relation"] or "") if row else "")
            )
            new_notes = (
                str(notes).strip()[:500]
                if notes is not None
                else (str(row["notes"] or "") if row else "")
            )
            await db.execute(
                "INSERT INTO person_cards(person_key, name, aliases, relation, habits, "
                "notes, source, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(person_key) DO UPDATE SET name=excluded.name, "
                "aliases=excluded.aliases, relation=excluded.relation, "
                "habits=excluded.habits, notes=excluded.notes, "
                "updated_at=excluded.updated_at",
                (
                    key,
                    new_name,
                    json.dumps(list(merged_aliases.values()), ensure_ascii=False),
                    new_relation,
                    json.dumps(merged_habits, ensure_ascii=False),
                    new_notes,
                    str(source or "")[:40],
                    time.time(),
                ),
            )
            await db.commit()
        return key

    async def get_person_card(self, person_key: str) -> dict | None:
        key = str(person_key or "").strip()
        if not key:
            return None
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM person_cards WHERE person_key = ?", (key,)
            )
            row = await cur.fetchone()
        return self._card_row(row) if row else None

    @staticmethod
    def _card_row(row) -> dict:
        return {
            "id": row["id"],
            "person_key": row["person_key"],
            "name": row["name"] or row["person_key"],
            "aliases": MemoryStore._aliases_of(row["aliases"]),
            "relation": row["relation"] or "",
            "habits": json.loads(row["habits"] or "{}")
            if str(row["habits"] or "").strip().startswith("{")
            else {},
            "notes": row["notes"] or "",
            "source": row["source"] or "",
            "updated_at": float(row["updated_at"] or 0),
        }

    async def list_person_cards(self, limit: int = 50) -> list[dict]:
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM person_cards ORDER BY updated_at DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            )
            rows = await cur.fetchall()
        return [self._card_row(r) for r in rows]

    async def match_person_cards(self, text: str, limit: int = 3) -> list[dict]:
        """按「名字或别名出现在这段话里」找人。"""
        t = str(text or "")
        if not t:
            return []
        hits: list[tuple[int, dict]] = []
        for card in await self.list_person_cards(200):
            names = [card["name"], card["person_key"]]
            names += [a["text"] for a in card["aliases"]]
            score = sum(1 for n in names if n and n in t)
            if score:
                hits.append((score, card))
        hits.sort(key=lambda x: -x[0])
        return [c for _, c in hits[: max(1, int(limit))]]

    async def remove_alias(self, person_key: str, alias: str) -> bool:
        key = str(person_key or "").strip()
        target = str(alias or "").strip()
        if not key or not target:
            return False
        async with self._connect() as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT * FROM person_cards WHERE person_key = ?", (key,)
            )
            row = await cur.fetchone()
            if not row:
                return False
            kept = [a for a in self._aliases_of(row["aliases"]) if a["text"] != target]
            await db.execute(
                "UPDATE person_cards SET aliases = ?, updated_at = ? WHERE person_key = ?",
                (json.dumps(kept, ensure_ascii=False), time.time(), key),
            )
            await db.commit()
        return True

    async def delete_person_card(self, person_key: str) -> bool:
        async with self._connect() as db:
            cur = await db.execute(
                "DELETE FROM person_cards WHERE person_key = ?",
                (str(person_key or "").strip(),),
            )
            await db.commit()
            return bool(cur.rowcount)

    async def touch(self, atom_id: int, *, refresh_ratio: float = 1.0) -> None:
        """被检索命中一次：更新访问时间、记一次回忆、然后**重置**存活时间。

        以前是 `expires_at = MAX(expires_at, now + 7天)`。这个写法有个问题：
        大多数记忆的 TTL 是 20~30 天，`MAX(26天, 7天)` 还是 26 天——**续命等于没续**。

        改成「回忆一次就重置计时器」（memory_system 的 EDM 也是这么做的）：
            expires_at = now + ttl_days * refresh_ratio

        `refresh_ratio=1.0` 表示整条 TTL 重来一遍。
        """
        now = time.time()
        async with self._connect() as db:
            await db.execute(
                "UPDATE atoms SET last_access = ?, "
                "recall_count = COALESCE(recall_count, 0) + 1, "
                "expires_at = ? + MAX(1.0, COALESCE(ttl_days, 1.0)) * 86400.0 * ? "
                "WHERE id = ?",
                (now, now, max(0.1, float(refresh_ratio)), atom_id),
            )
            await db.commit()

    # ---------- 睡眠强化 ----------

    async def recent_created(self, days: float = 3.0, limit: int = 500) -> list[Atom]:
        """近 N 天内新建的 active 原子（按创建时间）。"""
        cutoff = time.time() - max(0.1, float(days)) * 86400
        async with self._connect() as db:
            cursor = await db.execute(
                "SELECT * FROM atoms WHERE status = ? AND create_time >= ? "
                "ORDER BY create_time DESC LIMIT ?",
                (AtomStatus.ACTIVE.value, cutoff, max(1, int(limit))),
            )
            rows = await cursor.fetchall()
        return [self._row_to_atom(r) for r in rows]

    async def boost_atom(self, atom_id: int, importance: float, attribution: str = "") -> bool:
        """睡眠强化：上调重要性、reinforce+1、刷时间；可选写归因（self/other）。"""
        now = time.time()
        imp = round(max(0.0, min(0.95, float(importance))), 2)
        try:
            async with self._connect() as db:
                if attribution:
                    await db.execute(
                        "UPDATE atoms SET importance = ?, reinforce_count = reinforce_count + 1, "
                        "last_reinforce = ?, last_access = ?, "
                        "metadata = json_set(COALESCE(metadata,'{}'), '$.attribution', ?) "
                        "WHERE id = ?",
                        (imp, now, now, str(attribution), atom_id),
                    )
                else:
                    await db.execute(
                        "UPDATE atoms SET importance = ?, reinforce_count = reinforce_count + 1, "
                        "last_reinforce = ?, last_access = ? WHERE id = ?",
                        (imp, now, now, atom_id),
                    )
                await db.commit()
            return True
        except Exception as e:
            logger.warning(f"[human_like_mem] 强化原子失败: {e!r}")
            return False

    async def promote_to_hot(self, atom_id: int) -> bool:
        """只刷 last_access（提进热区），不改寿命、不 reinforce。"""
        try:
            async with self._connect() as db:
                await db.execute(
                    "UPDATE atoms SET last_access = ? WHERE id = ?",
                    (time.time(), atom_id),
                )
                await db.commit()
            return True
        except Exception as e:
            logger.warning(f"[human_like_mem] 提热区失败: {e!r}")
            return False

    # ---------- 统计 ----------

    async def get_stats(self) -> dict[str, Any]:
        async with self._connect() as db:
            c1 = await db.execute("SELECT COUNT(*) FROM memories")
            mem_n = int((await c1.fetchone())[0])
            c2 = await db.execute("SELECT status, COUNT(*) FROM atoms GROUP BY status")
            rows = await c2.fetchall()
        return {
            "memories": mem_n,
            "atoms": {str(r[0]): int(r[1]) for r in rows},
        }

    # ---------- 行 → 对象 ----------

    def _row_to_atom(self, row) -> Atom:
        def g(key, default=None):
            try:
                return row[key]
            except (IndexError, KeyError):
                return default

        try:
            ctx = json.loads(g("context") or "[]")
        except Exception:
            ctx = []
        try:
            meta = json.loads(g("metadata") or "{}")
        except Exception:
            meta = {}
        try:
            emeta = json.loads(g("emotion_meta") or "{}")
        except Exception:
            emeta = {}
        try:
            nmeta = json.loads(g("nature_meta") or "{}")
        except Exception:
            nmeta = {}
        return Atom(
            atom_id=int(g("id", 0) or 0),
            memory_id=int(g("memory_id", 0) or 0),
            content=str(g("content") or ""),
            layer=str(g("layer") or ""),
            mtype=str(g("mtype") or ""),
            subtype=str(g("subtype") or ""),
            classify_conf=float(g("classify_conf") or 0),
            nature=str(g("nature") or ""),
            nature_conf=float(g("nature_conf") or 0),
            nature_source=str(g("nature_source") or ""),
            nature_reason=str(g("nature_reason") or ""),
            nature_evidence=str(g("nature_evidence") or ""),
            nature_by=str(g("nature_by") or ""),
            nature_ver=int(g("nature_ver") or 0),
            nature_meta=nmeta if isinstance(nmeta, dict) else {},
            who_id=str(g("who_id") or ""),
            who_name=str(g("who_name") or ""),
            person_ids=(_json_list(g("person_ids"))),
            said_at=float(g("said_at") or 0),
            context=ctx if isinstance(ctx, list) else [],
            source=str(g("source") or ""),
            with_owner=bool(g("with_owner") or 0),
            partition_key=str(g("partition_key") or ""),
            topic=str(g("topic") or ""),
            privacy=str(g("privacy") or ""),
            evidence=str(g("evidence") or ""),
            recall_count=int(g("recall_count") or 0),
            valence=float(g("valence") or 0.0),
            arousal=float(g("arousal") or 0.0),
            emotion=str(g("emotion") or ""),
            emotion_conf=float(g("emotion_conf") or 0.0),
            emotion_meta=emeta if isinstance(emeta, dict) else {},
            status=str(g("status") or ""),
            importance=float(g("importance") or 0.5),
            create_time=float(g("create_time") or 0),
            last_access=float(g("last_access") or 0),
            last_reinforce=float(g("last_reinforce") or 0),
            reinforce_count=int(g("reinforce_count") or 0),
            ttl_days=float(g("ttl_days") or 0),
            expires_at=float(g("expires_at") or 0),
            session_id=str(g("session_id") or ""),
            persona_id=str(g("persona_id") or ""),
            metadata=meta if isinstance(meta, dict) else {},
            level=int(g("level") or 0),
            level_reason=str(g("level_reason") or ""),
            level_by=str(g("level_by") or ""),
            superseded_by=int(g("superseded_by") or 0),
            superseded_at=float(g("superseded_at") or 0),
            last_injected_at=float(g("last_injected_at") or 0),
        )

    # ---------- 活化因子（记忆自己冒出来） ----------

    async def upgrade_review_activation(
        self,
        atom_id: int,
        *,
        kind: str,
        spark: float,
        followup: int = 0,
        target: str = "",
        note: str = "",
    ) -> None:
        """给一条原子挂火花；若它原本只是「复习」种子，就地升级成火花。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT note FROM activations WHERE atom_id = ?", (int(atom_id),)
            )
            row = await cur.fetchone()
            if row is None:
                await db.execute(
                    "INSERT OR IGNORE INTO activations "
                    "(atom_id, kind, spark, hit_count, last_hit_at, followup, target, note, "
                    " enabled, created_at, next_at, review, review_level) "
                    "VALUES (?, ?, ?, 0, 0, ?, ?, ?, 1, ?, 0, 0, 0)",
                    (
                        int(atom_id), str(kind or "hot"), float(spark or 0),
                        int(followup or 0), str(target or ""), str(note or ""),
                        time.time(),
                    ),
                )
            elif str(row[0] or "") == "复习":
                await db.execute(
                    "UPDATE activations SET kind = ?, spark = ?, followup = ?, "
                    "target = ?, note = ?, next_at = 0, review = 0, review_level = 0 "
                    "WHERE atom_id = ?",
                    (
                        str(kind or "hot"), float(spark or 0), int(followup or 0),
                        str(target or ""), str(note or ""), int(atom_id),
                    ),
                )
            await db.commit()

    async def seed_activation(
        self,
        atom_id: int,
        *,
        kind: str,
        spark: float,
        followup: int = 0,
        target: str = "",
        note: str = "",
        next_at: float = 0.0,
        review: int = 0,
        review_level: int = 0,
    ) -> None:
        """给一条原子挂活化种子（已存在就跳过）。"""
        async with self._connect() as db:
            await db.execute(
                "INSERT OR IGNORE INTO activations "
                "(atom_id, kind, spark, hit_count, last_hit_at, followup, target, note, "
                " enabled, created_at, next_at, review, review_level) "
                "VALUES (?, ?, ?, 0, 0, ?, ?, ?, 1, ?, ?, ?, ?)",
                (
                    int(atom_id),
                    str(kind or "hot"),
                    float(spark or 0),
                    int(followup or 0),
                    str(target or ""),
                    str(note or ""),
                    time.time(),
                    float(next_at or 0),
                    int(review or 0),
                    int(review_level or 0),
                ),
            )
            await db.commit()

    async def get_activation(self, atom_id: int) -> dict | None:
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT * FROM activations WHERE atom_id=?", (int(atom_id),)
            )
            row = await cur.fetchone()
        return dict(row) if row else None

    async def count_atoms(self) -> int:
        """有效记忆总数（active/candidate/dormant），用来告诉她「脑子里一共多少条」。"""
        async with self._connect() as db:
            cur = await db.execute(
                "SELECT COUNT(*) FROM atoms WHERE status IN ('active','candidate','dormant')"
            )
            row = await cur.fetchone()
        try:
            return int((row or [0])[0] or 0)
        except (TypeError, IndexError, ValueError):
            return 0

    async def log_spark(self, session_id: str, atom_id: int, memory: str) -> int:
        """记一次「突然想起」（还没说话）。"""
        now = time.time()
        try:
            async with self._connect() as db:
                cur = await db.execute(
                    "INSERT INTO spark_log(session_id, atom_id, memory, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        str(session_id or "")[:200],
                        int(atom_id or 0),
                        str(memory or "")[:300],
                        now,
                    ),
                )
                await db.execute(
                    "DELETE FROM spark_log WHERE created_at < ?", (now - 2 * 86400,)
                )
                await db.commit()
                return int(cur.lastrowid or 0)
        except Exception:
            return 0

    async def attach_spark_said(self, session_id: str, said: str) -> None:
        """她刚回了话：把这句话挂到这次刚注入过的活化上。"""
        sid = str(session_id or "")
        text = str(said or "").strip()
        if not sid or not text:
            return
        now = time.time()
        try:
            async with self._connect() as db:
                await db.execute(
                    "UPDATE spark_log SET said = ? WHERE id = ("
                    "SELECT id FROM spark_log WHERE session_id = ? AND said = '' "
                    "AND created_at > ? ORDER BY id DESC LIMIT 1)",
                    (text[:300], sid, now - 600),
                )
                await db.commit()
        except Exception:
            pass

    async def latest_spark_note(self, session_id: str) -> dict | None:
        """取一条「说过但还没告诉她」的活化记录（1 小时内的）。"""
        sid = str(session_id or "")
        if not sid:
            return None
        try:
            async with self._connect() as db:
                db.row_factory = aiosqlite.Row
                cur = await db.execute(
                    "SELECT * FROM spark_log WHERE session_id = ? AND said != '' "
                    "AND noted = 0 AND created_at > ? ORDER BY id DESC LIMIT 1",
                    (sid, time.time() - 3600),
                )
                row = await cur.fetchone()
                return dict(row) if row else None
        except Exception:
            return None

    async def mark_spark_noted(self, spark_id: int) -> None:
        try:
            async with self._connect() as db:
                await db.execute(
                    "UPDATE spark_log SET noted = 1 WHERE id = ?", (int(spark_id),)
                )
                await db.commit()
        except Exception:
            pass

    _ACT_SELECT = (
        "a.*, t.content, t.importance, t.metadata, t.layer, t.level, "
        "t.emotion, t.valence, t.arousal, t.with_owner, t.evidence, "
        "t.nature, t.who_id, t.who_name, t.person_ids, t.said_at, t.create_time"
    )

    async def list_activations(self, *, kind: str = "", limit: int = 200) -> list[dict]:
        async with self._connect() as db:
            if kind:
                cur = await db.execute(
                    f"SELECT {self._ACT_SELECT} FROM activations a "
                    "JOIN atoms t ON t.id = a.atom_id "
                    "WHERE a.enabled=1 AND a.kind=? ORDER BY a.spark DESC LIMIT ?",
                    (str(kind), int(limit)),
                )
            else:
                cur = await db.execute(
                    f"SELECT {self._ACT_SELECT} FROM activations a "
                    "JOIN atoms t ON t.id = a.atom_id "
                    "WHERE a.enabled=1 ORDER BY a.spark DESC LIMIT ?",
                    (int(limit),),
                )
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def record_hit(self, atom_id: int, *, decay: float = 0.7, next_at: float = 0.0) -> None:
        """记一次命中：命中次数 +1、时间刷新、spark 衰减；next_at>0 时顺带排下次复习。"""
        async with self._connect() as db:
            if next_at:
                await db.execute(
                    "UPDATE activations SET hit_count = hit_count + 1, "
                    "last_hit_at = ?, spark = MAX(0.02, spark * ?), next_at = ? "
                    "WHERE atom_id = ?",
                    (time.time(), float(decay), float(next_at), int(atom_id)),
                )
            else:
                await db.execute(
                    "UPDATE activations SET hit_count = hit_count + 1, "
                    "last_hit_at = ?, spark = MAX(0.02, spark * ?) WHERE atom_id = ?",
                    (time.time(), float(decay), int(atom_id)),
                )
            await db.commit()

    async def set_activation_enabled(self, atom_id: int, enabled: bool) -> None:
        async with self._connect() as db:
            await db.execute(
                "UPDATE activations SET enabled=? WHERE atom_id=?",
                (1 if enabled else 0, int(atom_id)),
            )
            await db.commit()

    async def delete_activation(self, atom_id: int) -> None:
        async with self._connect() as db:
            await db.execute("DELETE FROM activations WHERE atom_id=?", (int(atom_id),))
            await db.commit()


__all__ = ["MemoryStore"]
