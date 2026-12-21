"""SQLite persistence for conversation history, notes, personal facts, reminders, and confirmations."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class MemoryStore:
    """Thread-safe lightweight SQLite store for Personal JARVIS."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
                    text TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'web',
                    actions_json TEXT,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_created_at
                    ON messages (created_at DESC);

                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_facts (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    due_at REAL NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_reminders_due
                    ON reminders (delivered, due_at ASC);

                CREATE TABLE IF NOT EXISTS pending_confirmations (
                    id TEXT PRIMARY KEY,
                    action TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    target TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------
    # Conversation history
    # ------------------------------------------------------------------

    def add_message(
        self,
        role: str,
        text: str,
        source: str = "web",
        actions: list[dict[str, Any]] | None = None,
    ) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO messages (role, text, source, actions_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    role,
                    text.strip(),
                    source,
                    json.dumps(actions, ensure_ascii=False) if actions else None,
                    time.time(),
                ),
            )
            return int(cursor.lastrowid)

    def get_recent_messages(self, limit: int = 16) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, role, text, source, actions_json, created_at
                FROM messages
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()

        messages: list[dict[str, Any]] = []
        for row in reversed(rows):
            actions = json.loads(row["actions_json"]) if row["actions_json"] else []
            messages.append(
                {
                    "id": row["id"],
                    "role": row["role"],
                    "text": row["text"],
                    "source": row["source"],
                    "actions": actions,
                    "created_at": row["created_at"],
                }
            )
        return messages

    def clear_messages(self) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM messages")
            return int(cursor.rowcount)

    # ------------------------------------------------------------------
    # Notes / Tasks
    # ------------------------------------------------------------------

    def add_note(self, title: str, content: str) -> dict[str, Any]:
        now = time.time()
        clean_title = (title or "Quick Note").strip()[:120]
        clean_content = (content or "").strip()[:4000]
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO notes (title, content, done, created_at, updated_at)
                VALUES (?, ?, 0, ?, ?)
                """,
                (clean_title, clean_content, now, now),
            )
            note_id = int(cursor.lastrowid)
        return {
            "id": note_id,
            "title": clean_title,
            "content": clean_content,
            "done": False,
            "created_at": now,
            "updated_at": now,
        }

    def list_notes(self, include_done: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        query = (
            "SELECT id, title, content, done, created_at, updated_at FROM notes "
            "ORDER BY done ASC, updated_at DESC LIMIT ?"
        )
        if not include_done:
            query = (
                "SELECT id, title, content, done, created_at, updated_at FROM notes "
                "WHERE done = 0 ORDER BY updated_at DESC LIMIT ?"
            )
        with self._lock, self._connect() as conn:
            rows = conn.execute(query, (max(1, limit),)).fetchall()
        return [
            {
                "id": row["id"],
                "title": row["title"],
                "content": row["content"],
                "done": bool(row["done"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def set_note_done(self, note_id: int, done: bool) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE notes SET done = ?, updated_at = ? WHERE id = ?",
                (1 if done else 0, time.time(), int(note_id)),
            )
            return cursor.rowcount > 0

    def delete_note(self, note_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM notes WHERE id = ?", (int(note_id),))
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Long-term personal facts / preferences
    # ------------------------------------------------------------------

    def set_fact(self, key: str, value: str) -> dict[str, Any]:
        clean_key = key.strip().lower()[:64]
        clean_value = value.strip()[:400]
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_facts (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (clean_key, clean_value, now),
            )
        return {"key": clean_key, "value": clean_value, "updated_at": now}

    def list_facts(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT key, value, updated_at
                FROM user_facts
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            ).fetchall()
        return [
            {"key": row["key"], "value": row["value"], "updated_at": row["updated_at"]}
            for row in rows
        ]

    def delete_fact(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM user_facts WHERE key = ?",
                (key.strip().lower(),),
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Reminders
    # ------------------------------------------------------------------

    def add_reminder(self, text: str, due_at: float) -> dict[str, Any]:
        now = time.time()
        clean_text = text.strip()[:300]
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO reminders (text, due_at, delivered, created_at)
                VALUES (?, ?, 0, ?)
                """,
                (clean_text, float(due_at), now),
            )
            rid = int(cursor.lastrowid)
        return {
            "id": rid,
            "text": clean_text,
            "due_at": float(due_at),
            "delivered": False,
            "created_at": now,
        }

    def list_reminders(self, include_delivered: bool = False, limit: int = 30) -> list[dict[str, Any]]:
        if include_delivered:
            sql = (
                "SELECT id, text, due_at, delivered, created_at FROM reminders "
                "ORDER BY delivered ASC, due_at ASC LIMIT ?"
            )
        else:
            sql = (
                "SELECT id, text, due_at, delivered, created_at FROM reminders "
                "WHERE delivered = 0 ORDER BY due_at ASC LIMIT ?"
            )
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, (max(1, limit),)).fetchall()
        return [
            {
                "id": row["id"],
                "text": row["text"],
                "due_at": row["due_at"],
                "delivered": bool(row["delivered"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def claim_due_reminders(self, now: float | None = None) -> list[dict[str, Any]]:
        """Atomically fetch and mark due reminders as delivered."""
        ts = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, text, due_at, created_at
                FROM reminders
                WHERE delivered = 0 AND due_at <= ?
                ORDER BY due_at ASC
                """,
                (ts,),
            ).fetchall()
            if not rows:
                return []
            ids = [row["id"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE reminders SET delivered = 1 WHERE id IN ({placeholders})",
                ids,
            )
        return [
            {
                "id": row["id"],
                "text": row["text"],
                "due_at": row["due_at"],
                "delivered": True,
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def delete_reminder(self, reminder_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute("DELETE FROM reminders WHERE id = ?", (int(reminder_id),))
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Pending confirmations for destructive/sensitive actions
    # ------------------------------------------------------------------

    def create_confirmation(
        self,
        action: str,
        params: dict[str, Any],
        summary: str,
        target: str,
        ttl_seconds: int = 90,
    ) -> dict[str, Any]:
        self.purge_expired_confirmations()
        action_id = uuid.uuid4().hex[:12]
        now = time.time()
        expires_at = now + max(15, ttl_seconds)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_confirmations (
                    id, action, params_json, summary, target, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    action,
                    json.dumps(params, ensure_ascii=False),
                    summary.strip(),
                    target,
                    now,
                    expires_at,
                ),
            )
        return {
            "id": action_id,
            "action": action,
            "params": params,
            "summary": summary.strip(),
            "target": target,
            "expires_at": expires_at,
        }

    def get_latest_confirmation(self) -> dict[str, Any] | None:
        self.purge_expired_confirmations()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, action, params_json, summary, target, created_at, expires_at
                FROM pending_confirmations
                ORDER BY created_at DESC
                LIMIT 1
                """
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "action": row["action"],
            "params": json.loads(row["params_json"]),
            "summary": row["summary"],
            "target": row["target"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

    def pop_confirmation(self, action_id: str | None = None) -> dict[str, Any] | None:
        self.purge_expired_confirmations()
        with self._lock, self._connect() as conn:
            if action_id:
                row = conn.execute(
                    """
                    SELECT id, action, params_json, summary, target, created_at, expires_at
                    FROM pending_confirmations
                    WHERE id = ?
                    """,
                    (action_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT id, action, params_json, summary, target, created_at, expires_at
                    FROM pending_confirmations
                    ORDER BY created_at DESC
                    LIMIT 1
                    """
                ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM pending_confirmations WHERE id = ?", (row["id"],))
        return {
            "id": row["id"],
            "action": row["action"],
            "params": json.loads(row["params_json"]),
            "summary": row["summary"],
            "target": row["target"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

    def purge_expired_confirmations(self) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM pending_confirmations WHERE expires_at <= ?",
                (time.time(),),
            )
            return int(cursor.rowcount)
