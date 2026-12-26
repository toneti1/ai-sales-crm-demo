"""Multi-tenant SQLite (WAL) lead repository with GDPR suppression & JSON sync.

Persists leads per workspace_id and chronological CRM activity events (with actor email).
The 'default' workspace remains synchronized with unified_leads.json for CLI compatibility.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dashboard.auth import init_auth_schema


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_email(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


def atomic_write_json(target_file: Path, payload: Dict[str, Any]) -> bytes:
    """Persist a JSON file atomically (tmp file + rename) and return written bytes."""
    target_file.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(
        dir=str(target_file.parent), suffix=".tmp", prefix=".leads-"
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp_path, str(target_file))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return raw


def _db_path_for(json_path: Path) -> Path:
    return json_path.with_suffix(".sqlite3")


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """Ensure multi-tenant columns exist on pre-existing SQLite databases."""
    leads_cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(leads)").fetchall()
    }
    if leads_cols and "workspace_id" not in leads_cols:
        conn.executescript(
            """
            CREATE TABLE leads_v2 (
                workspace_id TEXT NOT NULL DEFAULT 'default',
                place_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                status TEXT,
                priority TEXT,
                website_score INTEGER,
                created_at TEXT,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (workspace_id, place_id)
            );
            INSERT INTO leads_v2 (workspace_id, place_id, position, status, priority, website_score, created_at, payload_json)
            SELECT 'default', place_id, position, status, priority, website_score, created_at, payload_json FROM leads;
            DROP TABLE leads;
            ALTER TABLE leads_v2 RENAME TO leads;
            CREATE INDEX IF NOT EXISTS idx_leads_ws_status ON leads (workspace_id, status);
            CREATE INDEX IF NOT EXISTS idx_leads_ws_priority ON leads (workspace_id, priority);
            CREATE INDEX IF NOT EXISTS idx_leads_ws_score ON leads (workspace_id, website_score);
            """
        )

    event_cols = {
        str(r[1]) for r in conn.execute("PRAGMA table_info(lead_events)").fetchall()
    }
    if event_cols and "workspace_id" not in event_cols:
        conn.execute("ALTER TABLE lead_events ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'default'")
    if event_cols and "actor_email" not in event_cols:
        conn.execute("ALTER TABLE lead_events ADD COLUMN actor_email TEXT")


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS leads (
            workspace_id TEXT NOT NULL DEFAULT 'default',
            place_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            status TEXT,
            priority TEXT,
            website_score INTEGER,
            created_at TEXT,
            payload_json TEXT NOT NULL,
            PRIMARY KEY (workspace_id, place_id)
        );
        CREATE TABLE IF NOT EXISTS lead_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workspace_id TEXT NOT NULL DEFAULT 'default',
            place_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            actor_email TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    _migrate_schema(conn)
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_leads_ws_status ON leads (workspace_id, status);
        CREATE INDEX IF NOT EXISTS idx_leads_ws_priority ON leads (workspace_id, priority);
        CREATE INDEX IF NOT EXISTS idx_leads_ws_score ON leads (workspace_id, website_score);
        CREATE INDEX IF NOT EXISTS idx_lead_events_ws_place ON lead_events (workspace_id, place_id, id DESC);
        """
    )
    init_auth_schema(conn)
    return conn


class LeadRepository:
    """Thread-safe multi-tenant SQLite repository with GDPR suppression & JSON sync."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> Optional[str]:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _sync_unlocked(self, conn: sqlite3.Connection, json_path: Path, workspace_id: str) -> None:
        if workspace_id != "default":
            return
        if json_path.exists():
            raw_bytes = json_path.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            if sha == self._get_meta(conn, "last_synced_sha256"):
                return
            payload = json.loads(raw_bytes.decode("utf-8"))
        else:
            sha = "empty"
            if self._get_meta(conn, "last_synced_sha256") == sha:
                return
            payload = {"schemaVersion": 1, "leads": []}

        leads = payload.get("leads", [])
        existing_ids = {
            row["place_id"]
            for row in conn.execute(
                "SELECT place_id FROM leads WHERE workspace_id = 'default'"
            ).fetchall()
        }
        now = _now_iso()
        with conn:
            conn.execute("DELETE FROM leads WHERE workspace_id = 'default'")
            for idx, item in enumerate(leads):
                lead = item.get("lead") or {}
                place_id = lead.get("placeId")
                if not place_id:
                    continue
                score = lead.get("websiteScore")
                score_int = int(score) if isinstance(score, (int, float)) else None
                conn.execute(
                    "INSERT OR REPLACE INTO leads "
                    "(workspace_id, place_id, position, status, priority, website_score, created_at, payload_json) "
                    "VALUES ('default', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        place_id,
                        idx,
                        lead.get("status", "new"),
                        lead.get("priority", "medium"),
                        score_int,
                        lead.get("createdAt"),
                        json.dumps(item, ensure_ascii=False),
                    ),
                )
                if place_id not in existing_ids:
                    conn.execute(
                        "INSERT INTO lead_events (workspace_id, place_id, event_type, summary, actor_email, created_at) "
                        "VALUES ('default', ?, ?, ?, ?, ?)",
                        (
                            place_id,
                            "imported",
                            f"Lead imported ({lead.get('companyName') or place_id})",
                            "system",
                            lead.get("createdAt") or now,
                        ),
                    )
            self._set_meta(conn, "schema_version", str(payload.get("schemaVersion", 1)))
            self._set_meta(conn, "last_query_json", json.dumps(payload.get("lastQuery", {})))
            self._set_meta(conn, "last_synced_sha256", sha)

    def _build_payload_unlocked(self, conn: sqlite3.Connection, workspace_id: str) -> Dict[str, Any]:
        rows = conn.execute(
            "SELECT payload_json FROM leads WHERE workspace_id = ? ORDER BY position ASC",
            (workspace_id,),
        ).fetchall()
        leads = [json.loads(r["payload_json"]) for r in rows]
        schema_ver = int(self._get_meta(conn, "schema_version") or "1")
        payload: Dict[str, Any] = {
            "schemaVersion": schema_ver,
            "totalLeads": len(leads),
            "leads": leads,
        }
        if workspace_id == "default":
            last_query_raw = self._get_meta(conn, "last_query_json")
            if last_query_raw:
                parsed_q = json.loads(last_query_raw)
                if parsed_q:
                    payload["lastQuery"] = parsed_q
        return payload

    def _persist_snapshot_unlocked(
        self, conn: sqlite3.Connection, json_path: Path, workspace_id: str
    ) -> None:
        if workspace_id != "default":
            return
        payload = self._build_payload_unlocked(conn, "default")
        raw = atomic_write_json(json_path, payload)
        sha = hashlib.sha256(raw).hexdigest()
        with conn:
            self._set_meta(conn, "last_synced_sha256", sha)

    def _is_suppressed_unlocked(
        self, conn: sqlite3.Connection, workspace_id: str, email: Optional[str]
    ) -> bool:
        if not email:
            return False
        row = conn.execute(
            "SELECT 1 FROM suppressed_emails WHERE workspace_id = ? AND email_sha256 = ?",
            (workspace_id, _sha256_email(email)),
        ).fetchone()
        return row is not None

    def get_all(self, json_path: Path, workspace_id: str = "default") -> Dict[str, Any]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                return self._build_payload_unlocked(conn, workspace_id)
            finally:
                conn.close()

    def get_one(
        self, json_path: Path, place_id: str, workspace_id: str = "default"
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                row = conn.execute(
                    "SELECT payload_json FROM leads WHERE workspace_id = ? AND place_id = ?",
                    (workspace_id, place_id),
                ).fetchone()
                return json.loads(row["payload_json"]) if row else None
            finally:
                conn.close()

    def can_access_page(
        self, json_path: Path, filename: str, workspace_id: str
    ) -> bool:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                rows = conn.execute(
                    "SELECT payload_json FROM leads WHERE workspace_id = ?",
                    (workspace_id,),
                ).fetchall()
                target = Path(filename).name
                for r in rows:
                    saved = json.loads(r["payload_json"]).get("savedHtmlPath")
                    if saved and Path(str(saved).replace("\\", "/")).name == target:
                        return True
                return False
            finally:
                conn.close()

    def update_lead(
        self,
        json_path: Path,
        place_id: str,
        updates: Dict[str, Any],
        workspace_id: str = "default",
        actor_email: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                row = conn.execute(
                    "SELECT position, payload_json FROM leads WHERE workspace_id = ? AND place_id = ?",
                    (workspace_id, place_id),
                ).fetchone()
                if not row:
                    return None

                item = json.loads(row["payload_json"])
                lead_record = item.setdefault("lead", {})
                events: List[tuple[str, str]] = []

                for key, value in updates.items():
                    if key in ("coldEmail", "followUpEmail"):
                        existing = dict(item.get(key) or {})
                        existing["subject"] = value["subject"].strip()
                        existing["body"] = value["body"]
                        item[key] = existing
                        label = "Cold email" if key == "coldEmail" else "Follow-up email"
                        events.append(("email_edited", f"{label} draft updated"))
                        continue

                    prev = lead_record.get(key)
                    new_val = None if value is None else value
                    lead_record[key] = new_val
                    if prev != new_val:
                        if key == "status":
                            events.append(("status_changed", f"Status changed: {prev or 'new'} -> {new_val}"))
                        elif key == "priority":
                            events.append(("priority_changed", f"Priority changed: {prev or 'medium'} -> {new_val}"))
                        elif key == "notes":
                            events.append(("notes_updated", "Notes updated"))
                        elif key == "tags":
                            events.append(("tags_updated", f"Tags updated ({', '.join(new_val or []) or 'none'})"))
                        elif key == "emailSentAt" and new_val:
                            events.append(("email_sent", "Outreach email marked as sent"))

                now = _now_iso()
                score = lead_record.get("websiteScore")
                score_int = int(score) if isinstance(score, (int, float)) else None
                with conn:
                    conn.execute(
                        "UPDATE leads SET status = ?, priority = ?, website_score = ?, payload_json = ? "
                        "WHERE workspace_id = ? AND place_id = ?",
                        (
                            lead_record.get("status", "new"),
                            lead_record.get("priority", "medium"),
                            score_int,
                            json.dumps(item, ensure_ascii=False),
                            workspace_id,
                            place_id,
                        ),
                    )
                    for event_type, summary in events:
                        conn.execute(
                            "INSERT INTO lead_events (workspace_id, place_id, event_type, summary, actor_email, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)",
                            (workspace_id, place_id, event_type, summary, actor_email, now),
                        )

                self._persist_snapshot_unlocked(conn, json_path, workspace_id)
                return item
            finally:
                conn.close()

    def suppress_lead(
        self,
        json_path: Path,
        place_id: str,
        workspace_id: str = "default",
        actor_email: Optional[str] = None,
        reason: str = "gdpr_opt_out",
    ) -> Optional[Dict[str, Any]]:
        """GDPR Art. 21: redact PII email/notes and store SHA-256 hash in suppression list."""
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                row = conn.execute(
                    "SELECT payload_json FROM leads WHERE workspace_id = ? AND place_id = ?",
                    (workspace_id, place_id),
                ).fetchone()
                if not row:
                    return None
                item = json.loads(row["payload_json"])
                lead_record = item.setdefault("lead", {})
                raw_email = lead_record.get("email")
                now = _now_iso()
                with conn:
                    if isinstance(raw_email, str) and raw_email.strip():
                        conn.execute(
                            "INSERT OR REPLACE INTO suppressed_emails "
                            "(workspace_id, email_sha256, reason, suppressed_at) VALUES (?, ?, ?, ?)",
                            (workspace_id, _sha256_email(raw_email), reason, now),
                        )
                    lead_record["email"] = None
                    lead_record["notes"] = ""
                    lead_record["status"] = "declined"
                    tags = list(lead_record.get("tags") or [])
                    if "gdpr-suppressed" not in tags:
                        tags.append("gdpr-suppressed")
                    lead_record["tags"] = tags
                    conn.execute(
                        "UPDATE leads SET status = 'declined', payload_json = ? "
                        "WHERE workspace_id = ? AND place_id = ?",
                        (json.dumps(item, ensure_ascii=False), workspace_id, place_id),
                    )
                    conn.execute(
                        "INSERT INTO lead_events (workspace_id, place_id, event_type, summary, actor_email, created_at) "
                        "VALUES (?, ?, 'gdpr_suppressed', 'GDPR Art. 21 suppression: email & notes redacted', ?, ?)",
                        (workspace_id, place_id, actor_email, now),
                    )
                self._persist_snapshot_unlocked(conn, json_path, workspace_id)
                return item
            finally:
                conn.close()

    def delete_lead(
        self, json_path: Path, place_id: str, workspace_id: str = "default"
    ) -> bool:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                with conn:
                    cur = conn.execute(
                        "DELETE FROM leads WHERE workspace_id = ? AND place_id = ?",
                        (workspace_id, place_id),
                    )
                    conn.execute(
                        "DELETE FROM lead_events WHERE workspace_id = ? AND place_id = ?",
                        (workspace_id, place_id),
                    )
                    if cur.rowcount == 0:
                        return False
                self._persist_snapshot_unlocked(conn, json_path, workspace_id)
                return True
            finally:
                conn.close()

    def delete_all(self, json_path: Path, workspace_id: str = "default") -> int:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                count_row = conn.execute(
                    "SELECT COUNT(*) AS c FROM leads WHERE workspace_id = ?", (workspace_id,)
                ).fetchone()
                deleted = int(count_row["c"]) if count_row else 0
                with conn:
                    conn.execute("DELETE FROM leads WHERE workspace_id = ?", (workspace_id,))
                    conn.execute("DELETE FROM lead_events WHERE workspace_id = ?", (workspace_id,))
                self._persist_snapshot_unlocked(conn, json_path, workspace_id)
                return deleted
            finally:
                conn.close()

    def purge_workspace(self, json_path: Path, workspace_id: str) -> None:
        if workspace_id == "default":
            return
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                with conn:
                    conn.execute("DELETE FROM leads WHERE workspace_id = ?", (workspace_id,))
                    conn.execute("DELETE FROM lead_events WHERE workspace_id = ?", (workspace_id,))
                    conn.execute("DELETE FROM suppressed_emails WHERE workspace_id = ?", (workspace_id,))
                    conn.execute("DELETE FROM workspace_invites WHERE workspace_id = ?", (workspace_id,))
            finally:
                conn.close()

    def upsert_items(
        self,
        json_path: Path,
        items: List[Dict[str, Any]],
        workspace_id: str = "default",
        actor_email: Optional[str] = None,
    ) -> tuple[int, int]:
        """Insert new generated lead items (honoring GDPR suppression list). Returns (added, total)."""
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                max_row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) AS m FROM leads WHERE workspace_id = ?",
                    (workspace_id,),
                ).fetchone()
                next_pos = int(max_row["m"]) + 1 if max_row else 0
                added = 0
                now = _now_iso()
                with conn:
                    for item in items:
                        lead = item.setdefault("lead", {})
                        place_id = lead.get("placeId")
                        if not place_id:
                            continue
                        exists = conn.execute(
                            "SELECT 1 FROM leads WHERE workspace_id = ? AND place_id = ?",
                            (workspace_id, place_id),
                        ).fetchone()
                        if exists:
                            continue
                        if self._is_suppressed_unlocked(conn, workspace_id, lead.get("email")):
                            lead["email"] = None
                        score = lead.get("websiteScore")
                        score_int = int(score) if isinstance(score, (int, float)) else None
                        conn.execute(
                            "INSERT INTO leads "
                            "(workspace_id, place_id, position, status, priority, website_score, created_at, payload_json) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                workspace_id,
                                place_id,
                                next_pos,
                                lead.get("status", "new"),
                                lead.get("priority", "medium"),
                                score_int,
                                lead.get("createdAt") or now,
                                json.dumps(item, ensure_ascii=False),
                            ),
                        )
                        conn.execute(
                            "INSERT INTO lead_events (workspace_id, place_id, event_type, summary, actor_email, created_at) "
                            "VALUES (?, ?, 'imported', ?, ?, ?)",
                            (
                                workspace_id,
                                place_id,
                                f"Generated by pipeline ({lead.get('companyName') or place_id})",
                                actor_email or "pipeline",
                                now,
                            ),
                        )
                        next_pos += 1
                        added += 1
                self._persist_snapshot_unlocked(conn, json_path, workspace_id)
                total_row = conn.execute(
                    "SELECT COUNT(*) AS c FROM leads WHERE workspace_id = ?", (workspace_id,)
                ).fetchone()
                total = int(total_row["c"]) if total_row else 0
                return added, total
            finally:
                conn.close()

    def get_events(
        self,
        json_path: Path,
        place_id: str,
        limit: int = 50,
        workspace_id: str = "default",
    ) -> List[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                rows = conn.execute(
                    "SELECT id, place_id, event_type, summary, actor_email, created_at "
                    "FROM lead_events WHERE workspace_id = ? AND place_id = ? ORDER BY id DESC LIMIT ?",
                    (workspace_id, place_id, max(1, min(limit, 200))),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "placeId": r["place_id"],
                        "eventType": r["event_type"],
                        "summary": r["summary"],
                        "actorEmail": r["actor_email"],
                        "createdAt": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def get_workspace_events(
        self, json_path: Path, workspace_id: str, limit: int = 500
    ) -> List[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                rows = conn.execute(
                    "SELECT id, place_id, event_type, summary, actor_email, created_at "
                    "FROM lead_events WHERE workspace_id = ? ORDER BY id DESC LIMIT ?",
                    (workspace_id, max(1, min(limit, 1000))),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "placeId": r["place_id"],
                        "eventType": r["event_type"],
                        "summary": r["summary"],
                        "actorEmail": r["actor_email"],
                        "createdAt": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def health_stats(self, json_path: Path, workspace_id: str = "default") -> Dict[str, Any]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path, workspace_id)
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM leads WHERE workspace_id = ?", (workspace_id,)
                ).fetchone()
                return {
                    "ok": True,
                    "storage": "sqlite-wal",
                    "totalLeads": int(row["c"]) if row else 0,
                }
            finally:
                conn.close()
