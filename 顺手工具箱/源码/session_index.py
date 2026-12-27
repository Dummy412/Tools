from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional


SKIP_PREFIXES = (
    "<environment_context>",
    "<user_instructions>",
    "# AGENTS.md",
    "The following is the Codex agent history",
    "Another language model started to solve",
    "Side conversation boundary",
    "<turn_aborted>",
)

PARSER_VERSION = "1"

ROLE_LABELS = {
    "user": "我",
    "assistant": "助手",
}


def _clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_request(text: str) -> str:
    """Strip Codex's attachment header and keep only the user's actual request."""
    if not text.startswith("# Files mentioned by the user:"):
        return text
    marker = "## My request:"
    index = text.find(marker)
    if index >= 0:
        return text[index + len(marker) :].strip()
    return text


def _is_real_user_text(text: str) -> bool:
    if not text:
        return False
    stripped = text.lstrip()
    return not any(stripped.startswith(prefix) for prefix in SKIP_PREFIXES)


def _first_title(text: str) -> str:
    text = _clean_text(extract_request(text))
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"^#+\s*", "", line)
    return line[:80] + ("…" if len(line) > 80 else "")


def parse_iso(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_local(value: str, pattern: str = "%Y-%m-%d %H:%M") -> str:
    dt = parse_iso(value)
    if not dt:
        return value or ""
    return dt.astimezone().strftime(pattern)


def fmt_local_date(value: str) -> str:
    dt = parse_iso(value)
    if not dt:
        return ""
    return dt.astimezone().strftime("%Y-%m-%d")


@dataclass
class IndexStats:
    threads: int
    user_messages: int
    last_update: str
    index_path: str


class SessionIndex:
    """SQLite-backed, read-only index over local Codex session JSONL files."""

    def __init__(self, db_path: Path, sessions_root: Path):
        self.db_path = Path(db_path)
        self.sessions_root = Path(sessions_root)
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._create_schema()

    def _create_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT UNIQUE,
                    file_path TEXT NOT NULL,
                    cwd TEXT,
                    started_at TEXT,
                    ended_at TEXT,
                    title TEXT,
                    user_count INTEGER DEFAULT 0,
                    assistant_count INTEGER DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    thread_id INTEGER NOT NULL,
                    ts TEXT,
                    role TEXT NOT NULL,
                    phase TEXT,
                    text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
                CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'parser_version'"
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('parser_version', ?)",
                    (PARSER_VERSION,),
                )
            elif row["value"] != PARSER_VERSION:
                self._conn.execute("DELETE FROM messages")
                self._conn.execute("DELETE FROM threads")
                self._conn.execute("DELETE FROM files")
                self._conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('parser_version', ?)",
                    (PARSER_VERSION,),
                )

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def stats(self) -> IndexStats:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS t, COALESCE(SUM(user_count),0) AS u, COALESCE(MAX(ended_at),'') AS m FROM threads"
            ).fetchone()
        return IndexStats(
            threads=int(row["t"] or 0),
            user_messages=int(row["u"] or 0),
            last_update=row["m"] or "",
            index_path=str(self.db_path),
        )

    def _list_files(self) -> list[Path]:
        pattern = os.path.join(str(self.sessions_root), "**", "*.jsonl")
        return [Path(p) for p in glob.glob(pattern, recursive=True)]

    def _file_state(self) -> dict[str, tuple[float, int]]:
        with self._lock:
            rows = self._conn.execute("SELECT path, mtime, size FROM files").fetchall()
        return {row["path"]: (row["mtime"], row["size"]) for row in rows}

    def update_incremental(
        self,
        progress: Optional[Callable[[int, int, str], None]] = None,
        force: bool = False,
    ) -> tuple[int, int]:
        """Index new/changed files. Returns (updated_files, total_files)."""
        files = self._list_files()
        existing = {} if force else self._file_state()
        updated = 0
        total = len(files)
        for idx, path in enumerate(files, start=1):
            try:
                stat = path.stat()
            except OSError:
                continue
            key = str(path.resolve())
            old = existing.get(key)
            if not force and old and abs(old[0] - stat.st_mtime) < 0.001 and old[1] == stat.st_size:
                if progress:
                    progress(idx, total, path.name)
                continue
            try:
                self._index_file(path, key, stat.st_mtime, stat.st_size)
                updated += 1
            except (OSError, sqlite3.Error):
                continue
            if progress:
                progress(idx, total, path.name)
        self._drop_missing_files({str(p.resolve()) for p in files})
        return updated, total

    def rebuild(self, progress: Optional[Callable[[int, int, str], None]] = None) -> tuple[int, int]:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM messages")
            self._conn.execute("DELETE FROM threads")
            self._conn.execute("DELETE FROM files")
        return self.update_incremental(progress=progress, force=True)

    def _drop_missing_files(self, alive: set[str]) -> None:
        with self._lock:
            rows = self._conn.execute("SELECT path FROM files").fetchall()
            missing = [row["path"] for row in rows if row["path"] not in alive]
            if not missing:
                return
            with self._conn:
                for path in missing:
                    thread_rows = self._conn.execute(
                        "SELECT id FROM threads WHERE file_path = ?", (path,)
                    ).fetchall()
                    for row in thread_rows:
                        self._conn.execute("DELETE FROM messages WHERE thread_id = ?", (row["id"],))
                    self._conn.execute("DELETE FROM threads WHERE file_path = ?", (path,))
                    self._conn.execute("DELETE FROM files WHERE path = ?", (path,))

    def _index_file(self, path: Path, key: str, mtime: float, size: int) -> None:
        meta: dict = {}
        user_messages: list[dict] = []
        assistant_messages: list[dict] = []
        first_ts = ""
        last_ts = ""

        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                obj_type = obj.get("type")
                ts = obj.get("timestamp") or ""
                payload = obj.get("payload") or {}
                if obj_type == "session_meta" and not meta:
                    meta = payload
                    first_ts = payload.get("timestamp") or ts
                if not first_ts and ts:
                    first_ts = ts
                if ts:
                    last_ts = ts
                if obj_type != "response_item":
                    continue
                if payload.get("type") != "message":
                    continue
                role = payload.get("role")
                if role not in ("user", "assistant"):
                    continue
                content = payload.get("content") or []
                text = "".join(
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") in ("input_text", "output_text", "text")
                )
                text = _clean_text(text)
                if not text:
                    continue
                record = {
                    "ts": ts,
                    "role": role,
                    "phase": payload.get("phase") or "",
                    "text": text,
                }
                if role == "user":
                    if _is_real_user_text(text):
                        user_messages.append(record)
                else:
                    assistant_messages.append(record)

        if not user_messages:
            with self._lock, self._conn:
                self._conn.execute("DELETE FROM files WHERE path = ?", (key,))
            return

        session_id = str(meta.get("id") or meta.get("session_id") or path.stem)
        cwd = str(meta.get("cwd") or "")
        all_ts = [m["ts"] for m in user_messages + assistant_messages if m["ts"]]
        started_at = min(all_ts) if all_ts else first_ts
        ended_at = max(all_ts) if all_ts else last_ts
        title = _first_title(user_messages[0]["text"])

        with self._lock, self._conn:
            old = self._conn.execute(
                "SELECT id FROM threads WHERE session_id = ? OR file_path = ?",
                (session_id, key),
            ).fetchone()
            if old:
                self._conn.execute("DELETE FROM messages WHERE thread_id = ?", (old["id"],))
                self._conn.execute("DELETE FROM threads WHERE id = ?", (old["id"],))
            cursor = self._conn.execute(
                """
                INSERT INTO threads
                    (session_id, file_path, cwd, started_at, ended_at, title, user_count, assistant_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    key,
                    cwd,
                    started_at,
                    ended_at,
                    title,
                    len(user_messages),
                    len(assistant_messages),
                ),
            )
            thread_id = int(cursor.lastrowid)
            rows = []
            for msg in user_messages:
                rows.append((thread_id, msg["ts"], "user", msg["phase"], msg["text"]))
            for msg in assistant_messages:
                rows.append((thread_id, msg["ts"], "assistant", msg["phase"], msg["text"]))
            rows.sort(key=lambda item: item[1] or "")
            self._conn.executemany(
                "INSERT INTO messages (thread_id, ts, role, phase, text) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO files (path, mtime, size) VALUES (?, ?, ?)",
                (key, mtime, size),
            )

    def recent_threads(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, title, cwd, started_at, ended_at, user_count, assistant_count
                FROM threads ORDER BY ended_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def search(
        self,
        keyword: str,
        scope: str = "all",
        days: Optional[int] = None,
        limit: int = 500,
    ) -> list[dict]:
        terms = [term for term in re.split(r"\s+", keyword.strip()) if term]
        if not terms:
            return []
        where = []
        params: list = []
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("m.text LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped}%")
        if scope == "user":
            where.append("m.role = 'user'")
        elif scope == "assistant":
            where.append("m.role = 'assistant'")
        if days:
            cutoff = datetime.now(timezone.utc) - timedelta(days=days)
            where.append("m.ts >= ?")
            params.append(cutoff.strftime("%Y-%m-%dT%H:%M:%S"))
        params.append(limit)
        sql = f"""
            SELECT m.id, m.thread_id, m.ts, m.role, m.phase, m.text,
                   t.title, t.cwd, t.ended_at, t.user_count
            FROM messages m JOIN threads t ON t.id = m.thread_id
            WHERE {' AND '.join(where)}
            ORDER BY m.ts DESC
            LIMIT ?
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["snippet"] = self._make_snippet(item["text"], terms[0], 90)
            results.append(item)
        return results

    @staticmethod
    def _make_snippet(text: str, term: str, radius: int) -> str:
        flat = re.sub(r"\s+", " ", text).strip()
        pos = flat.lower().find(term.lower())
        if pos < 0:
            return flat[: radius * 2] + ("…" if len(flat) > radius * 2 else "")
        start = max(0, pos - radius)
        end = min(len(flat), pos + len(term) + radius)
        prefix = "…" if start > 0 else ""
        suffix = "…" if end < len(flat) else ""
        return f"{prefix}{flat[start:end]}{suffix}"

    def thread_detail(self, thread_id: int, max_assistant_chars: int = 1800) -> dict:
        with self._lock:
            thread = self._conn.execute(
                "SELECT * FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            messages = self._conn.execute(
                "SELECT id, ts, role, phase, text FROM messages WHERE thread_id = ? ORDER BY ts ASC, id ASC",
                (thread_id,),
            ).fetchall()
        if not thread:
            return {}
        rendered = []
        for msg in messages:
            text = msg["text"]
            if msg["role"] == "assistant" and len(text) > max_assistant_chars:
                text = text[:max_assistant_chars].rstrip() + "\n…（已截断）"
            rendered.append(
                {
                    "id": msg["id"],
                    "ts": msg["ts"],
                    "role": msg["role"],
                    "phase": msg["phase"],
                    "text": text,
                }
            )
        return {"thread": dict(thread), "messages": rendered}

    def daily_digest(self, local_date: Optional[str] = None) -> dict:
        local_now = datetime.now().astimezone()
        if local_date:
            day = datetime.strptime(local_date, "%Y-%m-%d").date()
        else:
            day = local_now.date()
        start_local = datetime(day.year, day.month, day.day, tzinfo=local_now.tzinfo)
        end_local = start_local + timedelta(days=1)
        start_utc = start_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        end_utc = end_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.id, m.thread_id, m.ts, m.role, m.text, t.title, t.cwd
                FROM messages m JOIN threads t ON t.id = m.thread_id
                WHERE m.ts >= ? AND m.ts < ? AND m.role = 'user'
                ORDER BY m.ts ASC
                """,
                (start_utc, end_utc),
            ).fetchall()
        threads: dict[int, dict] = {}
        for row in rows:
            item = threads.setdefault(
                row["thread_id"],
                {
                    "thread_id": row["thread_id"],
                    "title": row["title"],
                    "cwd": row["cwd"],
                    "prompts": [],
                },
            )
            item["prompts"].append({"ts": row["ts"], "text": row["text"]})
        ordered = sorted(
            threads.values(),
            key=lambda item: item["prompts"][0]["ts"] if item["prompts"] else "",
        )
        return {"date": day.strftime("%Y-%m-%d"), "threads": ordered, "user_messages": len(rows)}

    def export_markdown_digest(self, digest: dict) -> str:
        lines = [
            f"# Codex 今日小结 · {digest['date']}",
            "",
            f"- 话题：{len(digest['threads'])} 个",
            f"- 提问：{digest['user_messages']} 条",
            "",
        ]
        for thread in digest["threads"]:
            first_ts = thread["prompts"][0]["ts"] if thread["prompts"] else ""
            lines.append(f"## {fmt_local(first_ts, '%H:%M')} · {thread['title']}")
            if thread.get("cwd"):
                lines.append(f"`{thread['cwd']}`")
            lines.append("")
            for idx, prompt in enumerate(thread["prompts"], start=1):
                text = _clean_text(prompt["text"])
                text = extract_request(text)
                text = text.replace("\n", "\n   ")
                lines.append(f"{idx}. {text}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def default_sessions_root() -> Path:
    override = os.environ.get("SHUNSHOU_SESSIONS_ROOT")
    if override:
        return Path(override)
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".codex" / "sessions"

