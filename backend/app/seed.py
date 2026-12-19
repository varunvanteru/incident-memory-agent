from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.incidents import IncidentStore
from app.memory import HindsightMemoryService


def _days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


HISTORICAL_INCIDENTS: list[dict[str, Any]] = [
    {
        "code": "INC-041",
        "service": "checkout-api",
        "severity": "SEV-1",
        "title": "Redis ConnectionPoolExhausted on redis-cluster-prod-01",
        "deploy_sha": "v2.14.3 (sha:3b109c)",
        "error_log": "redis.exceptions.ConnectionError: Max connections (64) exhausted on redis-cluster-prod-01:6379; checkout/confirm 504 rate=29%",
        "worked_fix": "Ran `redis-cli CLIENT KILL TYPE normal IDLE 120` to flush leaked idle sockets, then bumped REDIS_MAX_CONNECTIONS from 64 to 256 via helm upgrade.",
        "failed_attempts": "Rolling-restarting checkout-api pods did NOT fix it—new pods immediately saturated the 64-connection ceiling within 45 seconds.",
        "postmortem_note": "GUARDRAIL: Never rely on pod restarts for Redis pool exhaustion on checkout-api. Check `billing-cron` overlap and verify REDIS_MAX_CONNECTIONS >= 256.",
        "resolved_by": "Maya Lin (Staff SRE)",
        "days_ago": 28,
    },
    {
        "code": "INC-048",
        "service": "checkout-api",
        "severity": "SEV-2",
        "title": "Checkout latency spike during hourly billing-cron batch",
        "deploy_sha": "v2.16.0 (sha:8821bc)",
        "error_log": "upstream checkout/confirm p99=9.8s; redis-cluster-prod-01 active_clients=63/64 while billing-cron holds pipelined sessions",
        "worked_fix": "Throttled billing-cron concurrency flag `--max-workers=4` and moved billing-cron onto dedicated Redis read replica `redis-batch-02`.",
        "failed_attempts": "Scaling checkout-api replicas from 6 to 14 made Redis contention worse by opening even more client pools.",
        "postmortem_note": "GUARDRAIL: Do NOT scale checkout-api replicas during Redis pool saturation—it multiplies open pools. Isolate or throttle billing-cron first.",
        "resolved_by": "Arjun Mehta (Platform Lead)",
        "days_ago": 19,
    },
    {
        "code": "INC-053",
        "service": "payments-worker",
        "severity": "SEV-1",
        "title": "PostgreSQL deadlock detected on ledger_entries table",
        "deploy_sha": "v4.6.2 (sha:19a4ef)",
        "error_log": "psycopg.errors.DeadlockDetected: Process blocked on ShareLock against ledger-reconciler during nightly settlement; Stripe webhook backlog rising",
        "worked_fix": "Paused `ledger-reconciler` cronjob (`kubectl scale cronjob/ledger-reconciler --replicas=0`), set `ADVISORY_LOCK_TIMEOUT=15s`, and drained Stripe webhook queue.",
        "failed_attempts": "Killing and restarting payments-worker pods left half-committed advisory locks and caused duplicate retry storms.",
        "postmortem_note": "GUARDRAIL: Never kill-9 payments-worker during a deadlock, and never drop incoming Stripe webhooks. Pause ledger-reconciler first so settlement completes cleanly.",
        "resolved_by": "Elena Vance (Payments Eng)",
        "days_ago": 16,
    },
    {
        "code": "INC-059",
        "service": "payments-worker",
        "severity": "SEV-2",
        "title": "Stripe webhook backlog > 1,500 after lock contention",
        "deploy_sha": "v4.8.0 (sha:66c19a)",
        "error_log": "DeadlockDetected between payments-worker and ledger-reconciler; webhook queue depth=1620",
        "worked_fix": "Enabled idempotent replay worker (`./scripts/replay_webhooks.sh --rate=100/s`) after pausing ledger-reconciler.",
        "failed_attempts": "Raising DB max_connections did not reduce row-level lock contention.",
        "postmortem_note": "Replay Stripe webhooks at <=100 req/s after clearing lock contention so downstream ledger_entries doesn't re-deadlock.",
        "resolved_by": "Arjun Mehta (Platform Lead)",
        "days_ago": 11,
    },
    {
        "code": "INC-064",
        "service": "auth-gateway",
        "severity": "SEV-1",
        "title": "502 Bad Gateway burst on /oauth/token following JWKS rotation",
        "deploy_sha": "v1.41.0 (sha:c04412)",
        "error_log": "JWKS key id missing in local cache; fallback fetch to identity-signer timed out; 502 rate=27%",
        "worked_fix": "Triggered pre-warm endpoint `POST /internal/jwks/refresh` on all auth-gateway pods and bumped JWKS cache TTL overlap to 6 hours.",
        "failed_attempts": "Performing a rolling restart of all auth-gateway pods caused a 3-minute total login outage because cold pods stampeded identity-signer simultaneously.",
        "postmortem_note": "GUARDRAIL: Never rolling-restart auth-gateway pods during JWKS rotation failures—always warm cache via `/internal/jwks/refresh` first.",
        "resolved_by": "Maya Lin (Staff SRE)",
        "days_ago": 9,
    },
    {
        "code": "INC-071",
        "service": "notification-dispatcher",
        "severity": "SEV-2",
        "title": "SES SMTP 454 throttling causing email queue lag",
        "deploy_sha": "v2.3.1 (sha:901de2)",
        "error_log": "smtplib.SMTPResponseException: (454, b'Throttling failure: Maximum sending rate exceeded') across transactional receipts",
        "worked_fix": "Switched notification-dispatcher to token-bucket rate limiter (`MAX_RATE_PER_SEC=40`) and routed marketing digests to secondary SQS low-priority queue.",
        "failed_attempts": "Retrying failed sends immediately with zero backoff triggered an exponential retry storm and got the IP temporarily graylisted.",
        "postmortem_note": "Always enforce exponential backoff + separate transactional receipts from bulk marketing notifications.",
        "resolved_by": "Devon Brooks (SRE)",
        "days_ago": 7,
    },
    {
        "code": "INC-078",
        "service": "edge-ingress",
        "severity": "SEV-1",
        "title": "TLS handshake failures on api.acme-shop.internal",
        "deploy_sha": "ingress-v1.12 (sha:5510ab)",
        "error_log": "x509: certificate has expired or is not yet valid: cert-manager renewal blocked by stale ACME HTTP-01 challenge ingress rule",
        "worked_fix": "Deleted stale `cm-acme-http-solver` ingress lock and ran `cmctl renew api-tls-secret -n ingress`.",
        "failed_attempts": "Restarting ingress-nginx controller pods kept serving the same expired mounted Secret.",
        "postmortem_note": "Check `kubectl describe certificate` and stale ACME solver ingresses before touching ingress controller pods.",
        "resolved_by": "Elena Vance (Payments Eng)",
        "days_ago": 5,
    },
    {
        "code": "INC-082",
        "service": "inventory-api",
        "severity": "SEV-2",
        "title": "N+1 SQL query regression causing CPU 98% on primary DB",
        "deploy_sha": "v5.11.2 (sha:aa7190)",
        "error_log": "RDS CPUUtilization=98.4%; slow query log dominated by `SELECT * FROM sku_variants WHERE product_id = $1` (42k execs/min)",
        "worked_fix": "Rolled back release v5.11.2 to v5.11.1 (`argocd app rollback inventory-api`) which restored eager-loaded batch query.",
        "failed_attempts": "Adding an extra read replica didn't help because the endpoint issued queries inside a write transaction pinned to primary.",
        "postmortem_note": "Any query regression inside a write transaction hits RDS primary—roll back first, optimize later.",
        "resolved_by": "Maya Lin (Staff SRE)",
        "days_ago": 3,
    },
]


async def seed_historical_incidents(
    store: IncidentStore,
    memory: HindsightMemoryService,
    force_hindsight: bool = False,
) -> dict[str, Any]:
    inserted_local = 0
    retained_hindsight = 0
    hindsight_errors: list[str] = []

    for item in HISTORICAL_INCIDENTS:
        created_ts = _days_ago(item["days_ago"])
        resolved_ts = _days_ago(max(item["days_ago"] - 0, 0))
        inserted = store.upsert_historical_incident(
            code=item["code"],
            service=item["service"],
            severity=item["severity"],
            title=item["title"],
            error_log=item["error_log"],
            deploy_sha=item["deploy_sha"],
            worked_fix=item["worked_fix"],
            failed_attempts=item["failed_attempts"],
            postmortem_note=item["postmortem_note"],
            resolved_by=item["resolved_by"],
            created_at=created_ts,
            resolved_at=resolved_ts,
        )
        if inserted:
            inserted_local += 1

        if memory.is_configured and (inserted or force_hindsight):
            ok, err = await memory.retain_lesson(
                document_id=item["code"],
                service=item["service"],
                severity=item["severity"],
                title=item["title"],
                error_log=item["error_log"],
                worked_fix=item["worked_fix"],
                failed_attempts=item["failed_attempts"],
                postmortem_note=item["postmortem_note"],
                resolved_by=item["resolved_by"],
                timestamp=created_ts,
            )
            if ok:
                retained_hindsight += 1
            elif err:
                hindsight_errors.append(f"{item['code']}: {err}")

    if retained_hindsight > 0:
        store.add_memory_event(
            incident_code="SEED",
            event_type="retained",
            summary=f"Seeded {retained_hindsight} historical post-mortems into Hindsight bank '{memory.bank_id}'",
            details={"count": retained_hindsight},
        )

    return {
        "total_templates": len(HISTORICAL_INCIDENTS),
        "inserted_local": inserted_local,
        "retained_hindsight": retained_hindsight,
        "hindsight_configured": memory.is_configured,
        "errors": hindsight_errors[:3],
    }
