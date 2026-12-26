"""SQLite (WAL) lead repository with automatic JSON snapshot synchronization.

Persists leads and chronological CRM activity events in a local SQLite database
alongside the JSON snapshot (for compatibility with integrate.py and portable demos).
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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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
            place_id TEXT PRIMARY KEY,
            position INTEGER NOT NULL,
            status TEXT,
            priority TEXT,
            website_score INTEGER,
            created_at TEXT,
            payload_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_leads_status ON leads (status);
        CREATE INDEX IF NOT EXISTS idx_leads_priority ON leads (priority);
        CREATE INDEX IF NOT EXISTS idx_leads_score ON leads (website_score);
        CREATE TABLE IF NOT EXISTS lead_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            place_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            summary TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_lead_events_place ON lead_events (place_id, id DESC);
        """
    )
    return conn


class LeadRepository:
    """Thread-safe SQLite repository keeping JSON snapshot & activity timeline in sync."""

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

    def _sync_unlocked(self, conn: sqlite3.Connection, json_path: Path) -> None:
        if json_path.exists():
            raw_bytes = json_path.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            stored_sha = self._get_meta(conn, "last_synced_sha256")
            if sha == stored_sha:
                return
            payload = json.loads(raw_bytes.decode("utf-8"))
        else:
            sha = "empty"
            stored_sha = self._get_meta(conn, "last_synced_sha256")
            if stored_sha == sha:
                return
            payload = {"schemaVersion": 1, "leads": []}

        leads = payload.get("leads", [])
        existing_ids = {
            row["place_id"]
            for row in conn.execute("SELECT place_id FROM leads").fetchall()
        }
        now = _now_iso()
        with conn:
            conn.execute("DELETE FROM leads")
            for idx, item in enumerate(leads):
                lead = item.get("lead") or {}
                place_id = lead.get("placeId")
                if not place_id:
                    continue
                score = lead.get("websiteScore")
                score_int = int(score) if isinstance(score, (int, float)) else None
                conn.execute(
                    "INSERT OR REPLACE INTO leads "
                    "(place_id, position, status, priority, website_score, created_at, payload_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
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
                        "INSERT INTO lead_events (place_id, event_type, summary, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (
                            place_id,
                            "imported",
                            f"Lead imported ({lead.get('companyName') or place_id})",
                            lead.get("createdAt") or now,
                        ),
                    )
            self._set_meta(conn, "schema_version", str(payload.get("schemaVersion", 1)))
            self._set_meta(conn, "last_query_json", json.dumps(payload.get("lastQuery", {})))
            self._set_meta(conn, "last_synced_sha256", sha)

    def _build_payload_unlocked(self, conn: sqlite3.Connection) -> Dict[str, Any]:
        rows = conn.execute(
            "SELECT payload_json FROM leads ORDER BY position ASC"
        ).fetchall()
        leads = [json.loads(r["payload_json"]) for r in rows]
        schema_ver = int(self._get_meta(conn, "schema_version") or "1")
        last_query_raw = self._get_meta(conn, "last_query_json")
        payload: Dict[str, Any] = {
            "schemaVersion": schema_ver,
            "totalLeads": len(leads),
            "leads": leads,
        }
        if last_query_raw:
            parsed_q = json.loads(last_query_raw)
            if parsed_q:
                payload["lastQuery"] = parsed_q
        return payload

    def _persist_snapshot_unlocked(self, conn: sqlite3.Connection, json_path: Path) -> None:
        payload = self._build_payload_unlocked(conn)
        raw = atomic_write_json(json_path, payload)
        sha = hashlib.sha256(raw).hexdigest()
        with conn:
            self._set_meta(conn, "last_synced_sha256", sha)

    def get_all(self, json_path: Path) -> Dict[str, Any]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                return self._build_payload_unlocked(conn)
            finally:
                conn.close()

    def get_one(self, json_path: Path, place_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                row = conn.execute(
                    "SELECT payload_json FROM leads WHERE place_id = ?", (place_id,)
                ).fetchone()
                return json.loads(row["payload_json"]) if row else None
            finally:
                conn.close()

    def update_lead(
        self, json_path: Path, place_id: str, updates: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                row = conn.execute(
                    "SELECT position, payload_json FROM leads WHERE place_id = ?",
                    (place_id,),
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
                        "WHERE place_id = ?",
                        (
                            lead_record.get("status", "new"),
                            lead_record.get("priority", "medium"),
                            score_int,
                            json.dumps(item, ensure_ascii=False),
                            place_id,
                        ),
                    )
                    for event_type, summary in events:
                        conn.execute(
                            "INSERT INTO lead_events (place_id, event_type, summary, created_at) "
                            "VALUES (?, ?, ?, ?)",
                            (place_id, event_type, summary, now),
                        )

                self._persist_snapshot_unlocked(conn, json_path)
                return item
            finally:
                conn.close()

    def delete_lead(self, json_path: Path, place_id: str) -> bool:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                with conn:
                    cur = conn.execute("DELETE FROM leads WHERE place_id = ?", (place_id,))
                    conn.execute("DELETE FROM lead_events WHERE place_id = ?", (place_id,))
                    if cur.rowcount == 0:
                        return False
                self._persist_snapshot_unlocked(conn, json_path)
                return True
            finally:
                conn.close()

    def delete_all(self, json_path: Path) -> int:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                count_row = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()
                deleted = int(count_row["c"]) if count_row else 0
                with conn:
                    conn.execute("DELETE FROM leads")
                    conn.execute("DELETE FROM lead_events")
                self._persist_snapshot_unlocked(conn, json_path)
                return deleted
            finally:
                conn.close()

    def upsert_items(self, json_path: Path, items: List[Dict[str, Any]]) -> tuple[int, int]:
        """Insert new generated lead items (skipping existing placeIds). Returns (added, total)."""
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                max_row = conn.execute("SELECT COALESCE(MAX(position), -1) AS m FROM leads").fetchone()
                next_pos = int(max_row["m"]) + 1 if max_row else 0
                added = 0
                now = _now_iso()
                with conn:
                    for item in items:
                        lead = item.get("lead") or {}
                        place_id = lead.get("placeId")
                        if not place_id:
                            continue
                        exists = conn.execute(
                            "SELECT 1 FROM leads WHERE place_id = ?", (place_id,)
                        ).fetchone()
                        if exists:
                            continue
                        score = lead.get("websiteScore")
                        score_int = int(score) if isinstance(score, (int, float)) else None
                        conn.execute(
                            "INSERT INTO leads "
                            "(place_id, position, status, priority, website_score, created_at, payload_json) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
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
                            "INSERT INTO lead_events (place_id, event_type, summary, created_at) "
                            "VALUES (?, ?, ?, ?)",
                            (
                                place_id,
                                "imported",
                                f"Generated by pipeline ({lead.get('companyName') or place_id})",
                                now,
                            ),
                        )
                        next_pos += 1
                        added += 1
                self._persist_snapshot_unlocked(conn, json_path)
                total_row = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()
                total = int(total_row["c"]) if total_row else 0
                return added, total
            finally:
                conn.close()

    def get_events(self, json_path: Path, place_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                rows = conn.execute(
                    "SELECT id, place_id, event_type, summary, created_at "
                    "FROM lead_events WHERE place_id = ? ORDER BY id DESC LIMIT ?",
                    (place_id, max(1, min(limit, 200))),
                ).fetchall()
                return [
                    {
                        "id": r["id"],
                        "placeId": r["place_id"],
                        "eventType": r["event_type"],
                        "summary": r["summary"],
                        "createdAt": r["created_at"],
                    }
                    for r in rows
                ]
            finally:
                conn.close()

    def health_stats(self, json_path: Path) -> Dict[str, Any]:
        with self._lock:
            conn = _connect(_db_path_for(json_path))
            try:
                self._sync_unlocked(conn, json_path)
                row = conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()
                return {
                    "ok": True,
                    "storage": "sqlite-wal",
                    "totalLeads": int(row["c"]) if row else 0,
                }
            finally:
                conn.close()
