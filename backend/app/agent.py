from __future__ import annotations

from dataclasses import asdict
from typing import Any

from app.incidents import IncidentStore
from app.llm import GroqLLMClient
from app.memory import HindsightMemoryService, MemoryContext


STATELESS_SYSTEM_PROMPT = (
    "You are an Engineering & DevOps assistant with NO access to past incident history, deployment regressions, "
    "or team preferences. Based solely on the current alert or PR diff, provide general troubleshooting advice. "
    "Be honest in `memory_impact_note` that no historical memory was available."
)

MEMORY_SYSTEM_PROMPT = (
    "You are an Engineering & DevOps AI Agent powered by Hindsight institutional memory. "
    "You have access to recalled past incidents, deployment history, and synthesized team rules/preferences. "
    "Prioritize proven institutional fixes and standing team preferences over generic advice, "
    "explicitly cite past incident IDs when present, list failed actions under `avoid_steps`, and explain in "
    "`memory_impact_note` how Hindsight memory shaped your recommendation."
)


class IncidentTriageAgent:
    def __init__(self, store: IncidentStore, memory: HindsightMemoryService, llm: GroqLLMClient):
        self.store = store
        self.memory = memory
        self.llm = llm

    async def triage(
        self, incident_id: str, use_memory: bool = True, model: str | None = None
    ) -> dict[str, Any]:
        incident = self.store.get_incident(incident_id)
        if not incident:
            raise KeyError(f"Incident {incident_id!r} not found.")

        mem_ctx = MemoryContext(used_hindsight=False)
        if use_memory:
            mem_ctx = await self.memory.recall_and_reflect(
                service=incident["service"],
                title=incident["title"],
                error_log=incident["error_log"],
            )
            if mem_ctx.recalled:
                self.store.add_memory_event(
                    incident_code=incident["code"],
                    event_type="recalled",
                    summary=f"Recalled {len(mem_ctx.recalled)} past memories for {incident['service']}",
                    details={"snippets": [m.text[:180] for m in mem_ctx.recalled[:3]]},
                )
            if mem_ctx.reflection:
                self.store.add_memory_event(
                    incident_code=incident["code"],
                    event_type="reflected",
                    summary=f"Hindsight synthesized SRE guidance for {incident['code']}",
                    details={"reflection": mem_ctx.reflection[:260]},
                )

        user_prompt = self._build_user_prompt(incident, mem_ctx if use_memory else None)
        system_prompt = MEMORY_SYSTEM_PROMPT if use_memory else STATELESS_SYSTEM_PROMPT

        report, recovery_used, model_used = await self.llm.generate_triage(system_prompt, user_prompt, model=model)
        recalled_dicts = [asdict(m) for m in mem_ctx.recalled]

        updated = self.store.save_triage(
            incident["id"],
            diagnosis=report.model_dump(),
            recalled_memories=recalled_dicts,
            reflection_text=mem_ctx.reflection,
            used_memory=use_memory,
            llm_recovery_used=recovery_used,
        )
        return {
            "incident": updated,
            "model_used": model_used,
            "memory_error": mem_ctx.error,
        }

    def _build_user_prompt(self, incident: dict[str, Any], mem_ctx: MemoryContext | None) -> str:
        lines = [
            "=== ACTIVE INCIDENT / DEVOPS REQUEST ===",
            f"Incident Code: {incident['code']}",
            f"Service: {incident['service']}",
            f"Severity: {incident['severity']}",
            f"Title: {incident['title']}",
            f"Deploy / Version: {incident['deploy_sha'] or 'unknown'}",
            f"Details / Error Log:\n{incident['error_log']}",
        ]

        if mem_ctx is None:
            lines.append("\n=== HINDSIGHT MEMORY ===\nDISABLED (Stateless mode — no historical context provided).")
            return "\n".join(lines)

        lines.append("\n=== HINDSIGHT RECALLED MEMORIES ===")
        if mem_ctx.recalled:
            for idx, m in enumerate(mem_ctx.recalled, start=1):
                tag_str = ", ".join(m.tags) if m.tags else "general"
                lines.append(f"{idx}. [{m.memory_type} | {tag_str}] {m.text}")
        else:
            lines.append("No prior matching incidents were found in Hindsight for this signature yet.")

        if mem_ctx.reflection:
            lines.append("\n=== HINDSIGHT REFLECTION (LEARNED LESSONS & PREFERENCES) ===")
            lines.append(mem_ctx.reflection)
        if mem_ctx.reflection_facts:
            lines.append("\nSupporting facts:")
            for fact in mem_ctx.reflection_facts:
                lines.append(f"- {fact}")
        if mem_ctx.error:
            lines.append(f"\nNote: Hindsight partial warning: {mem_ctx.error}")

        return "\n".join(lines)

    async def chat_followup(
        self,
        incident_id: str,
        *,
        message: str,
        use_memory: bool = True,
        model: str | None = None,
    ) -> dict[str, Any]:
        incident = self.store.get_incident(incident_id)
        if not incident:
            raise KeyError(f"Incident {incident_id!r} not found.")

        self.store.add_message(incident["id"], role="user", content=message)

        mem_ctx = MemoryContext(used_hindsight=False)
        if use_memory:
            mem_ctx = await self.memory.recall_and_reflect(
                service=incident["service"],
                title=f"{incident['title']} — Follow-up: {message[:180]}",
                error_log=incident["error_log"],
            )

        context_block = self._build_user_prompt(incident, mem_ctx if use_memory else None)
        if incident.get("diagnosis"):
            diag = incident["diagnosis"]
            context_block += (
                f"\n\n=== CURRENT DIAGNOSIS ===\n"
                f"Root cause: {diag.get('root_cause')}\n"
                f"Recommended: {'; '.join(diag.get('recommended_steps', []))}\n"
                f"Avoid: {'; '.join(diag.get('avoid_steps', []))}"
            )

        history_msgs = [{"role": "user", "content": context_block}]
        for m in self.store.list_messages(incident["id"])[-8:]:
            history_msgs.append({"role": m["role"], "content": m["content"]})

        system_prompt = (
            "You are an Engineering & DevOps AI assistant helping an engineer handle a live incident or deploy. "
            "Follow all recalled Hindsight team preferences, guardrails, and past post-mortems strictly. "
            "If the engineer expresses a preference or rule (e.g., 'always use ArgoCD instead of kubectl', "
            "'never auto-restart auth pods'), acknowledge it and extract it into `learned_preference`."
            if use_memory
            else "You are an Engineering & DevOps assistant in stateless mode (no Hindsight memory). Answer concisely."
        )

        reply, model_used = await self.llm.generate_followup(system_prompt, history_msgs, model=model)
        learned_pref = reply.learned_preference.strip() if use_memory else ""

        retained_pref = False
        if learned_pref:
            doc_id = f"PREF-{incident['code']}-{len(incident.get('messages', [])) + 1}"
            retained_pref, _ = await self.memory.retain_preference(
                document_id=doc_id,
                service=incident["service"],
                preference_text=learned_pref,
            )
            if retained_pref:
                self.store.add_memory_event(
                    incident_code=incident["code"],
                    event_type="retained",
                    summary=f"Learned team preference for {incident['service']}: {learned_pref[:120]}",
                    details={"preference": learned_pref},
                )

        self.store.add_message(
            incident["id"],
            role="assistant",
            content=reply.answer,
            learned_preference=learned_pref if retained_pref else "",
            model_used=model_used,
        )

        updated = self.store.get_incident(incident["id"])
        return {
            "incident": updated,
            "learned_preference": learned_pref if retained_pref else "",
            "model_used": model_used,
        }

    async def resolve_and_learn(
        self,
        incident_id: str,
        *,
        worked_fix: str,
        failed_attempts: str,
        postmortem_note: str,
        resolved_by: str,
    ) -> dict[str, Any]:
        incident = self.store.get_incident(incident_id)
        if not incident:
            raise KeyError(f"Incident {incident_id!r} not found.")

        updated = self.store.resolve_incident(
            incident["id"],
            worked_fix=worked_fix,
            failed_attempts=failed_attempts,
            postmortem_note=postmortem_note,
            resolved_by=resolved_by,
        )

        retained, retain_error = await self.memory.retain_lesson(
            document_id=updated["code"],
            service=updated["service"],
            severity=updated["severity"],
            title=updated["title"],
            error_log=updated["error_log"],
            worked_fix=worked_fix,
            failed_attempts=failed_attempts,
            postmortem_note=postmortem_note,
            resolved_by=resolved_by,
        )

        if retained:
            self.store.add_memory_event(
                incident_code=updated["code"],
                event_type="retained",
                summary=f"Learned from {updated['code']} ({updated['service']}): {worked_fix[:120]}",
                details={
                    "worked_fix": worked_fix,
                    "failed_attempts": failed_attempts,
                    "postmortem_note": postmortem_note,
                },
            )

        return {
            "incident": updated,
            "retained_in_hindsight": retained,
            "retain_error": retain_error,
        }
