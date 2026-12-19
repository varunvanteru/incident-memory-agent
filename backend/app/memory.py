from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from hindsight_client import Hindsight

from app.config import Settings

logger = logging.getLogger("incident_agent.memory")

BANK_MISSION = (
    "You are the institutional Engineering & DevOps memory for a production SRE team. "
    "Track production incidents, deployment failures, root causes, fixes that worked, "
    "fixes that failed or caused regressions, and team engineering preferences/guardrails."
)

RETAIN_MISSION = (
    "Extract concrete Engineering & DevOps facts: service name, symptom or deploy trigger, "
    "root cause, exact commands/runbooks that succeeded, fixes that FAILED (to avoid), "
    "and user/team preferences (such as preferred CLI tools, rollback policies, or coding guardrails)."
)

OBSERVATIONS_MISSION = (
    "Synthesize recurring failure patterns across services and deployments, which fixes consistently "
    "work vs. fail, and team preferences or operational guardrails."
)

REFLECT_MISSION = (
    "Give concise, actionable Engineering & DevOps guidance grounded in past incidents, deployment "
    "history, and team preferences. Explicitly warn against previously failed fixes."
)


@dataclass
class RecalledMemory:
    text: str
    memory_type: str = "experience"
    context: str | None = None
    occurred_at: str | None = None
    tags: list[str] = field(default_factory=list)
    score: float | None = None


@dataclass
class MemoryContext:
    used_hindsight: bool
    recalled: list[RecalledMemory] = field(default_factory=list)
    reflection: str = ""
    reflection_facts: list[str] = field(default_factory=list)
    error: str | None = None


def _extract_based_on_facts(based_on: Any, limit: int = 8) -> list[str]:
    """Normalize ReflectBasedOn (or list) into readable fact strings."""
    if based_on is None:
        return []
    if isinstance(based_on, list):
        items = based_on
    else:
        items = [
            *(getattr(based_on, "memories", None) or []),
            *(getattr(based_on, "mental_models", None) or []),
            *(getattr(based_on, "directives", None) or []),
        ]
    facts: list[str] = []
    for item in items[:limit]:
        text = (
            getattr(item, "text", None)
            or getattr(item, "content", None)
            or getattr(item, "name", None)
            or (item.get("text") if isinstance(item, dict) else None)
            or str(item)
        )
        if text:
            facts.append(str(text))
    return facts


class HindsightMemoryService:
    """Wraps Hindsight Cloud (aretain / arecall / areflect) for Engineering & DevOps learning."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.bank_id = settings.hindsight_bank_id
        self._bank_initialized = False
        self._client: Hindsight | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.hindsight_api_key.strip())

    def _get_client(self) -> Hindsight:
        if not self.is_configured:
            raise RuntimeError("HINDSIGHT_API_KEY is not configured in backend/.env.")
        if self._client is None:
            self._client = Hindsight(
                base_url=self.settings.hindsight_base_url.rstrip("/"),
                api_key=self.settings.hindsight_api_key.strip(),
                timeout=60.0,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001
                pass
            self._client = None

    async def ensure_bank(self) -> None:
        if self._bank_initialized or not self.is_configured:
            return
        client = self._get_client()
        try:
            await client.acreate_bank(
                bank_id=self.bank_id,
                name="Engineering & DevOps Incident Memory",
                mission=BANK_MISSION,
                retain_mission=RETAIN_MISSION,
                observations_mission=OBSERVATIONS_MISSION,
                reflect_mission=REFLECT_MISSION,
                enable_observations=True,
            )
            self._bank_initialized = True
        except Exception as exc:  # noqa: BLE001
            logger.info("ensure_bank note for %s: %s", self.bank_id, exc)
            self._bank_initialized = True

    async def recall_and_reflect(self, service: str, title: str, error_log: str) -> MemoryContext:
        if not self.is_configured:
            return MemoryContext(
                used_hindsight=False,
                error="HINDSIGHT_API_KEY is missing in backend/.env.",
            )

        await self.ensure_bank()
        client = self._get_client()
        query = (
            f"Service: {service}\n"
            f"Alert / Change: {title}\n"
            f"Details: {error_log[:800]}\n"
            "Find past incidents, deployment failures, fixes that worked, fixes that failed, and team preferences."
        )

        recalled: list[RecalledMemory] = []
        reflection_text = ""
        reflection_facts: list[str] = []
        errors: list[str] = []

        try:
            recall_resp = await client.arecall(
                bank_id=self.bank_id,
                query=query,
                budget="mid",
                max_tokens=2048,
            )
            for item in getattr(recall_resp, "results", []) or []:
                score = None
                scores = getattr(item, "scores", None)
                if isinstance(scores, dict) and scores:
                    numeric = [float(v) for v in scores.values() if isinstance(v, (int, float))]
                    score = max(numeric) if numeric else None
                recalled.append(
                    RecalledMemory(
                        text=getattr(item, "text", "") or "",
                        memory_type=str(getattr(item, "type", None) or "experience"),
                        context=getattr(item, "context", None),
                        occurred_at=str(
                            getattr(item, "occurred_start", None) or getattr(item, "mentioned_at", None) or ""
                        )
                        or None,
                        tags=list(getattr(item, "tags", None) or []),
                        score=score,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hindsight recall failed: %s", exc)
            errors.append(f"recall failed: {exc}")

        try:
            reflect_query = (
                f"For an active issue on '{service}' ({title}), what is the most likely root cause, "
                "which remediation steps have proven to work, which actions previously failed or should be avoided, "
                "and what team preferences/tooling rules apply?"
            )
            reflect_resp = await client.areflect(
                bank_id=self.bank_id,
                query=reflect_query,
                budget="low",
                include_facts=True,
            )
            reflection_text = (getattr(reflect_resp, "text", "") or "").strip()
            reflection_facts = _extract_based_on_facts(getattr(reflect_resp, "based_on", None), limit=8)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hindsight reflect failed: %s", exc)
            errors.append(f"reflect failed: {exc}")

        return MemoryContext(
            used_hindsight=not (len(errors) == 2),
            recalled=recalled[:10],
            reflection=reflection_text,
            reflection_facts=reflection_facts,
            error="; ".join(errors) if errors else None,
        )

    async def retain_lesson(
        self,
        *,
        document_id: str,
        service: str,
        severity: str,
        title: str,
        error_log: str,
        worked_fix: str,
        failed_attempts: str,
        postmortem_note: str,
        resolved_by: str,
        timestamp: str | None = None,
    ) -> tuple[bool, str | None]:
        if not self.is_configured:
            return False, "HINDSIGHT_API_KEY is missing in backend/.env."

        await self.ensure_bank()
        client = self._get_client()

        parts = [
            f"Incident {document_id} on service {service} (severity: {severity}).",
            f"Alert Title: {title}",
            f"Error Log Signature: {error_log.strip()}",
            f"PROVEN FIX (what worked): {worked_fix.strip()}",
        ]
        if failed_attempts.strip():
            parts.append(f"FAILED / AVOID ACTIONS (did NOT work or caused issues): {failed_attempts.strip()}")
        if postmortem_note.strip():
            parts.append(f"POST-MORTEM LESSON & GUARDRAIL: {postmortem_note.strip()}")
        parts.append(f"Resolved by: {resolved_by.strip() or 'on-call engineer'}")

        content = "\n".join(parts)
        try:
            await client.aretain(
                bank_id=self.bank_id,
                content=content,
                timestamp=timestamp,
                context=f"postmortem:{service}",
                document_id=document_id,
                metadata={
                    "incident_id": document_id,
                    "service": service,
                    "severity": severity,
                    "resolved_by": resolved_by or "on-call",
                },
                tags=[service, severity.lower(), "incident-postmortem"],
            )
            return True, None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hindsight retain failed for %s: %s", document_id, exc)
            return False, str(exc)

    async def retain_preference(
        self,
        *,
        document_id: str,
        service: str,
        preference_text: str,
        author: str = "On-Call Engineer",
    ) -> tuple[bool, str | None]:
        if not self.is_configured:
            return False, "HINDSIGHT_API_KEY is missing in backend/.env."

        await self.ensure_bank()
        client = self._get_client()
        content = (
            f"TEAM PREFERENCE / WORKFLOW RULE (for {service}): {preference_text.strip()}\n"
            f"Requested by: {author}. Future diagnostics and runbooks MUST follow this preference."
        )
        try:
            await client.aretain(
                bank_id=self.bank_id,
                content=content,
                context=f"preference:{service}",
                document_id=document_id,
                metadata={"service": service, "kind": "team-preference", "author": author},
                tags=[service, "team-preference"],
            )
            return True, None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Hindsight retain_preference failed: %s", exc)
            return False, str(exc)

    async def custom_reflect(self, query: str) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "ok": False,
                "answer": "",
                "facts": [],
                "error": "HINDSIGHT_API_KEY is missing in backend/.env.",
            }
        await self.ensure_bank()
        client = self._get_client()
        try:
            resp = await client.areflect(
                bank_id=self.bank_id,
                query=query,
                budget="mid",
                include_facts=True,
            )
            facts = _extract_based_on_facts(getattr(resp, "based_on", None), limit=10)
            return {
                "ok": True,
                "answer": (getattr(resp, "text", "") or "").strip(),
                "facts": facts,
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "answer": "", "facts": [], "error": str(exc)}
