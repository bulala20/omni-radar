"""双引擎持久化存储层（默认零配置 SQLite；配置 MYSQL_DSN 自动切换 MySQL）。

职责：
1. 幂等写入 items（UNIQUE(source, external_id)），自动累计 seen_count；
2. 记录 pushed_at 标记，支撑飞书/企微/钉钉“增量零重复推送”；
3. 记录 runs 运行日志（耗时、抓取数、失败数、LLM 降级状态、Token 成本），支撑 72 小时稳态审计。
"""
from __future__ import annotations

import json
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .collectors import RawItem
from .config import StorageConfig

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT,
    summary TEXT,
    channel TEXT DEFAULT 'ai',
    grade TEXT DEFAULT 'B',
    reason TEXT DEFAULT '',
    digest TEXT DEFAULT '',
    pre_score REAL DEFAULT 0,
    rrf_score REAL DEFAULT 0,
    metrics TEXT DEFAULT '{}',
    published TEXT DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    seen_count INTEGER DEFAULT 1,
    pushed INTEGER DEFAULT 0,
    pushed_at TEXT DEFAULT '',
    UNIQUE(source, external_id)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL,
    raw_count INTEGER DEFAULT 0,
    unique_count INTEGER DEFAULT 0,
    new_count INTEGER DEFAULT 0,
    sa_count INTEGER DEFAULT 0,
    wiki_written INTEGER DEFAULT 0,
    pushed_count INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0,
    llm_mode TEXT DEFAULT 'fallback',
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    estimated_cost_cny REAL DEFAULT 0.0,
    elapsed_sec REAL DEFAULT 0.0,
    status TEXT DEFAULT 'ok'
);
"""

MYSQL_SCHEMA_ITEMS = """
CREATE TABLE IF NOT EXISTS items (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    source VARCHAR(120) NOT NULL,
    external_id VARCHAR(255) NOT NULL,
    title VARCHAR(500) NOT NULL,
    url TEXT,
    summary TEXT,
    channel VARCHAR(32) DEFAULT 'ai',
    grade VARCHAR(8) DEFAULT 'B',
    reason VARCHAR(500) DEFAULT '',
    digest VARCHAR(500) DEFAULT '',
    pre_score DOUBLE DEFAULT 0,
    rrf_score DOUBLE DEFAULT 0,
    metrics TEXT,
    published VARCHAR(64) DEFAULT '',
    first_seen VARCHAR(32) NOT NULL,
    last_seen VARCHAR(32) NOT NULL,
    seen_count INT DEFAULT 1,
    pushed TINYINT DEFAULT 0,
    pushed_at VARCHAR(64) DEFAULT '',
    UNIQUE KEY uk_source_ext (source, external_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

MYSQL_SCHEMA_RUNS = """
CREATE TABLE IF NOT EXISTS runs (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    run_at VARCHAR(64) NOT NULL,
    raw_count INT DEFAULT 0,
    unique_count INT DEFAULT 0,
    new_count INT DEFAULT 0,
    sa_count INT DEFAULT 0,
    wiki_written INT DEFAULT 0,
    pushed_count INT DEFAULT 0,
    error_count INT DEFAULT 0,
    llm_mode VARCHAR(32) DEFAULT 'fallback',
    prompt_tokens INT DEFAULT 0,
    completion_tokens INT DEFAULT 0,
    estimated_cost_cny DOUBLE DEFAULT 0.0,
    elapsed_sec DOUBLE DEFAULT 0.0,
    status VARCHAR(32) DEFAULT 'ok'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


class RadarRepository:
    """统一存储仓库，屏蔽 SQLite 与 MySQL 占位符和连接差异。"""

    def __init__(self, cfg: StorageConfig):
        self.cfg = cfg
        self.backend = "sqlite"
        self.conn: Any = None
        self._ph = "?"

        if cfg.mysql_dsn:
            self._init_mysql(cfg.mysql_dsn)
        else:
            self._init_sqlite(cfg.sqlite_path)

    def _init_sqlite(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SQLITE_SCHEMA)
        self.conn.commit()
        self.backend = "sqlite"
        self._ph = "?"

    def _init_mysql(self, dsn: str) -> None:
        import pymysql  # 仅在配置 MYSQL_DSN 时按需导入

        parsed = urllib.parse.urlparse(dsn)
        self.conn = pymysql.connect(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 3306,
            user=urllib.parse.unquote(parsed.username or "root"),
            password=urllib.parse.unquote(parsed.password or ""),
            database=parsed.path.lstrip("/") or "omni_radar",
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
        )
        with self.conn.cursor() as cur:
            cur.execute(MYSQL_SCHEMA_ITEMS)
            cur.execute(MYSQL_SCHEMA_RUNS)
        self.conn.commit()
        self.backend = "mysql"
        self._ph = "%s"

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        q = sql.replace("?", self._ph) if self._ph != "?" else sql
        cur = self.conn.cursor()
        cur.execute(q, params)
        return cur

    def upsert_raw(self, item: RawItem, today: str) -> tuple[bool, int]:
        """幂等插入或更新条目出现频次，返回 (is_new, seen_count)。"""
        cur = self._exec(
            "SELECT id, seen_count FROM items WHERE source=? AND external_id=?",
            (item.source, item.external_id[:250]),
        )
        row = cur.fetchone()
        metrics_json = json.dumps(item.metrics or {}, ensure_ascii=False)
        if row:
            rid = row["id"]
            new_cnt = int(row["seen_count"]) + 1
            self._exec(
                "UPDATE items SET last_seen=?, seen_count=?, metrics=? WHERE id=?",
                (today, new_cnt, metrics_json, rid),
            )
            return False, new_cnt

        self._exec(
            """INSERT INTO items
               (source, external_id, title, url, summary, metrics, published, first_seen, last_seen, seen_count)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
            (
                item.source[:118],
                item.external_id[:250],
                item.title[:490],
                item.url,
                item.summary,
                metrics_json,
                item.published,
                today,
                today,
            ),
        )
        return True, 1

    def update_evaluation(
        self,
        source: str,
        external_id: str,
        channel: str,
        grade: str,
        reason: str,
        digest: str,
        pre_score: float,
        rrf_score: float,
    ) -> None:
        self._exec(
            """UPDATE items
               SET channel=?, grade=?, reason=?, digest=?, pre_score=?, rrf_score=?
               WHERE source=? AND external_id=?""",
            (channel, grade, reason[:490], digest[:490], pre_score, rrf_score, source[:118], external_id[:250]),
        )

    def fetch_unpushed_high_value(self, grades: tuple[str, ...] = ("S", "A"), limit: int = 10) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in grades)
        cur = self._exec(
            f"""SELECT id, source, external_id, title, url, channel, grade, reason, digest, rrf_score, seen_count, last_seen
                FROM items
                WHERE pushed = 0 AND grade IN ({placeholders})
                ORDER BY CASE grade WHEN 'S' THEN 0 WHEN 'A' THEN 1 ELSE 2 END, rrf_score DESC
                LIMIT ?""",
            (*grades, limit),
        )
        return [dict(r) for r in cur.fetchall()]

    def mark_pushed(self, item_ids: list[int]) -> None:
        if not item_ids:
            return
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        placeholders = ",".join("?" for _ in item_ids)
        self._exec(
            f"UPDATE items SET pushed = 1, pushed_at = ? WHERE id IN ({placeholders})",
            (now_iso, *item_ids),
        )

    def record_run(self, stats: dict[str, Any]) -> None:
        self._exec(
            """INSERT INTO runs
               (run_at, raw_count, unique_count, new_count, sa_count, wiki_written,
                pushed_count, error_count, llm_mode, prompt_tokens, completion_tokens,
                estimated_cost_cny, elapsed_sec, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                stats["run_at"],
                stats["raw_count"],
                stats["unique_count"],
                stats["new_count"],
                stats["sa_count"],
                stats["wiki_written"],
                stats["pushed_count"],
                stats["error_count"],
                stats["llm_mode"],
                stats["prompt_tokens"],
                stats["completion_tokens"],
                stats["estimated_cost_cny"],
                stats["elapsed_sec"],
                stats["status"],
            ),
        )

    def query_recent_items(self, limit: int = 500) -> list[dict[str, Any]]:
        cur = self._exec(
            "SELECT * FROM items ORDER BY last_seen DESC, rrf_score DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]

    def query_recent_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        cur = self._exec(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in cur.fetchall()]

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        if self.conn:
            self.conn.close()
