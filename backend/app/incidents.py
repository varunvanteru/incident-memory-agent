from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


DEMO_ALERT_PRESETS: list[dict[str, str]] = [
    {
        "id": "preset-checkout-redis",
        "category": "Incident Response",
        "label": "checkout-api: Redis Pool Exhausted",
        "service": "checkout-api",
        "severity": "SEV-1",
        "title": "Redis ConnectionPoolExhausted & 504 Gateway Timeouts after release",
        "deploy_sha": "v2.18.4 (sha:9f3a1c)",
        "error_log": (
            "2026-12-19T06:01:12Z ERROR [checkout-api] redis.exceptions.ConnectionError: "
            "Max connections (64) exhausted on redis-cluster-prod-01:6379; "
            "upstream checkout/confirm timed out after 5000ms (p99=11.4s, 504 rate=34%). "
            "Coincides with hourly billing-cron batch window."
        ),
    },
    {
        "id": "preset-payments-deadlock",
        "category": "Incident Response",
        "label": "payments-worker: Postgres Deadlock",
        "service": "payments-worker",
        "severity": "SEV-1",
        "title": "PostgreSQL deadlock detected on ledger_entries during settlement",
        "deploy_sha": "v4.9.0 (sha:4c82d0)",
        "error_log": (
            "2026-12-19T06:05:44Z CRITICAL [payments-worker] psycopg.errors.DeadlockDetected: "
            "deadlock detected; Process 18422 waits for ShareLock on transaction 99218471; "
            "blocked by Process 18399 (ledger-reconciler). Stripe webhook queue backlog: 1,840 jobs."
        ),
    },
    {
        "id": "preset-auth-jwks",
        "category": "Incident Response",
        "label": "auth-gateway: 502 After Key Rotation",
        "service": "auth-gateway",
        "severity": "SEV-2",
        "title": "Elevated 502 Bad Gateway on /oauth/token after JWKS key rotation",
        "deploy_sha": "v1.44.2 (sha:7b12ea)",
        "error_log": (
            "2026-12-19T06:09:03Z ERROR [auth-gateway] JWKS key id 'kid-2026-12' not found in local cache; "
            "fallback fetch to identity-signer timed out (context deadline exceeded). "
            "Edge proxy returning 502 on 22% of token exchanges."
        ),
    },
    {
        "id": "preset-deploy-risk",
        "category": "DevOps Pipeline",
        "label": "inventory-api: Pre-Deploy Risk Check",
        "service": "inventory-api",
        "severity": "SEV-2",
        "title": "CI/CD Pre-Deploy Gate: PR #842 modifies sku_variants lookup inside checkout transaction",
        "deploy_sha": "pr-842 -> v5.12.0-rc1",
        "error_log": (
            "CI/CD Pipeline Diff Summary [inventory-api PR #842]:\n"
            "- Adds lazy-loaded `sku_variants` relationship inside `@db.write_transaction` on `/v2/cart/reserve`\n"
            "- Helm chart sets `replicaCount: 10`, `readReplicaFallback: true`\n"
            "- Scheduled release window: 14:00 UTC (peak traffic)"
        ),
    },
    {
        "id": "preset-search-oom",
        "category": "Live Learning",
        "label": "search-indexer: Pod OOMKilled (137)",
        "service": "search-indexer",
        "severity": "SEV-2",
        "title": "Kubernetes pod search-indexer-7d9f killed with OOMKilled (exit 137)",
        "deploy_sha": "v3.2.1 (sha:e019fa)",
        "error_log": (
            "2026-12-19T06:12:30Z WARN [kubelet] Container search-indexer terminated: "
            "Reason=OOMKilled ExitCode=137 memory_usage=4096Mi/4096Mi during catalog re-index "
            "(bulk batch size=5000 docs)."
        ),
    },
]


class IncidentStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    code TEXT UNIQUE NOT NULL,
                    service TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    title TEXT NOT NULL,
                    error_log TEXT NOT NULL,
                    deploy_sha TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    origin TEXT NOT NULL DEFAULT 'live',
                    diagnosis_json TEXT,
                    recalled_json TEXT,
                    reflection_text TEXT,
                    used_memory INTEGER NOT NULL DEFAULT 1,
                    llm_recovery_used INTEGER NOT NULL DEFAULT 0,
                    resolution_worked TEXT,
                    resolution_failed TEXT,
                    postmortem_note TEXT,
                    resolved_by TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );

                CREATE TABLE IF NOT EXISTS memory_events (
                    id TEXT PRIMARY KEY,
                    incident_code TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS incident_messages (
                    id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    learned_preference TEXT DEFAULT '',
                    model_used TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    def _next_code(self, conn: sqlite3.Connection, prefix: str = "INC") -> str:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM incidents WHERE code LIKE ?",
            (f"{prefix}-%",),
        ).fetchone()
        num = int(row["cnt"]) + 101
        return f"{prefix}-{num}"

    def _row_to_dict(self, row: sqlite3.Row, messages: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {
            "id": row["id"],
            "code": row["code"],
            "service": row["service"],
            "severity": row["severity"],
            "title": row["title"],
            "error_log": row["error_log"],
            "deploy_sha": row["deploy_sha"],
            "status": row["status"],
            "origin": row["origin"],
            "diagnosis": json.loads(row["diagnosis_json"]) if row["diagnosis_json"] else None,
            "recalled_memories": json.loads(row["recalled_json"]) if row["recalled_json"] else [],
            "reflection_text": row["reflection_text"] or "",
            "used_memory": bool(row["used_memory"]),
            "llm_recovery_used": bool(row["llm_recovery_used"]),
            "resolution_worked": row["resolution_worked"] or "",
            "resolution_failed": row["resolution_failed"] or "",
            "postmortem_note": row["postmortem_note"] or "",
            "resolved_by": row["resolved_by"] or "",
            "created_at": row["created_at"],
            "resolved_at": row["resolved_at"],
            "messages": messages if messages is not None else [],
        }

    def list_messages(self, incident_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incident_messages WHERE incident_id = ? ORDER BY created_at ASC",
                (incident_id,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "learned_preference": r["learned_preference"] or "",
                    "model_used": r["model_used"] or "",
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def add_message(
        self,
        incident_id: str,
        *,
        role: str,
        content: str,
        learned_preference: str = "",
        model_used: str = "",
    ) -> dict[str, Any]:
        msg_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO incident_messages (id, incident_id, role, content, learned_preference, model_used, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, incident_id, role, content, learned_preference, model_used, now),
            )
            conn.commit()
        return {
            "id": msg_id,
            "role": role,
            "content": content,
            "learned_preference": learned_preference,
            "model_used": model_used,
            "created_at": now,
        }

    def list_incidents(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM incidents ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
            result = []
            for r in rows:
                msgs = conn.execute(
                    "SELECT * FROM incident_messages WHERE incident_id = ? ORDER BY created_at ASC",
                    (r["id"],),
                ).fetchall()
                msg_list = [
                    {
                        "id": m["id"],
                        "role": m["role"],
                        "content": m["content"],
                        "learned_preference": m["learned_preference"] or "",
                        "model_used": m["model_used"] or "",
                        "created_at": m["created_at"],
                    }
                    for m in msgs
                ]
                result.append(self._row_to_dict(r, msg_list))
            return result

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE id = ? OR code = ?", (incident_id, incident_id)).fetchone()
            if not row:
                return None
            msgs = self.list_messages(row["id"])
            return self._row_to_dict(row, msgs)

    def create_incident(
        self,
        *,
        service: str,
        severity: str,
        title: str,
        error_log: str,
        deploy_sha: str = "",
        origin: str = "live",
        code: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            inc_id = str(uuid.uuid4())
            assigned_code = code or self._next_code(conn)
            now = created_at or utcnow_iso()
            conn.execute(
                """
                INSERT INTO incidents (id, code, service, severity, title, error_log, deploy_sha, status, origin, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (inc_id, assigned_code, service, severity, title, error_log, deploy_sha, origin, now),
            )
            conn.commit()
            return self.get_incident(inc_id)  # type: ignore[return-value]

    def upsert_historical_incident(
        self,
        *,
        code: str,
        service: str,
        severity: str,
        title: str,
        error_log: str,
        deploy_sha: str,
        worked_fix: str,
        failed_attempts: str,
        postmortem_note: str,
        resolved_by: str,
        created_at: str,
        resolved_at: str,
    ) -> bool:
        with self._connect() as conn:
            existing = conn.execute("SELECT id FROM incidents WHERE code = ?", (code,)).fetchone()
            if existing:
                return False
            conn.execute(
                """
                INSERT INTO incidents (
                    id, code, service, severity, title, error_log, deploy_sha,
                    status, origin, resolution_worked, resolution_failed, postmortem_note,
                    resolved_by, created_at, resolved_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'resolved', 'seeded', ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    code,
                    service,
                    severity,
                    title,
                    error_log,
                    deploy_sha,
                    worked_fix,
                    failed_attempts,
                    postmortem_note,
                    resolved_by,
                    created_at,
                    resolved_at,
                ),
            )
            conn.commit()
            return True

    def save_triage(
        self,
        incident_id: str,
        *,
        diagnosis: dict[str, Any],
        recalled_memories: list[dict[str, Any]],
        reflection_text: str,
        used_memory: bool,
        llm_recovery_used: bool,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE incidents
                SET diagnosis_json = ?, recalled_json = ?, reflection_text = ?,
                    used_memory = ?, llm_recovery_used = ?
                WHERE id = ?
                """,
                (
                    json.dumps(diagnosis),
                    json.dumps(recalled_memories),
                    reflection_text,
                    1 if used_memory else 0,
                    1 if llm_recovery_used else 0,
                    incident_id,
                ),
            )
            conn.commit()
        return self.get_incident(incident_id)  # type: ignore[return-value]

    def resolve_incident(
        self,
        incident_id: str,
        *,
        worked_fix: str,
        failed_attempts: str,
        postmortem_note: str,
        resolved_by: str,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE incidents
                SET status = 'resolved',
                    resolution_worked = ?,
                    resolution_failed = ?,
                    postmortem_note = ?,
                    resolved_by = ?,
                    resolved_at = ?
                WHERE id = ?
                """,
                (worked_fix, failed_attempts, postmortem_note, resolved_by, utcnow_iso(), incident_id),
            )
            conn.commit()
        return self.get_incident(incident_id)  # type: ignore[return-value]

    def add_memory_event(
        self,
        *,
        incident_code: str,
        event_type: str,
        summary: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event_id = str(uuid.uuid4())
        now = utcnow_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_events (id, incident_code, event_type, summary, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (event_id, incident_code, event_type, summary, json.dumps(details or {}), now),
            )
            conn.commit()
        return {
            "id": event_id,
            "incident_code": incident_code,
            "event_type": event_type,
            "summary": summary,
            "details": details or {},
            "created_at": now,
        }

    def list_memory_events(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_events ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "incident_code": r["incident_code"],
                    "event_type": r["event_type"],
                    "summary": r["summary"],
                    "details": json.loads(r["details_json"]) if r["details_json"] else {},
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
