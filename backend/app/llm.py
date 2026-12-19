from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.config import AVAILABLE_GROQ_MODELS, Settings

logger = logging.getLogger("incident_agent.llm")

THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
FENCE_BLOCK = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class TriageReport(BaseModel):
    root_cause: str = Field(..., description="Likely root cause of the incident or deployment risk")
    confidence: str = Field(..., description="High, Medium, or Low with brief justification")
    recommended_steps: list[str] = Field(..., description="Ordered remediation or mitigation steps")
    avoid_steps: list[str] = Field(
        default_factory=list,
        description="Actions to avoid based on past failures or operational guardrails",
    )
    past_incident_refs: list[str] = Field(
        default_factory=list,
        description="Past incident IDs or patterns referenced from Hindsight memory",
    )
    memory_impact_note: str = Field(
        default="",
        description="How recalled memory or team preferences changed this diagnosis",
    )


class FollowupReply(BaseModel):
    answer: str = Field(..., description="Direct, concise SRE answer tailored to team history & preferences")
    learned_preference: str = Field(
        default="",
        description=(
            "If the user stated a standing team preference, tooling rule, or correction "
            "(e.g. 'use ArgoCD instead of kubectl', 'never restart auth-gateway'), extract it cleanly; "
            "otherwise leave empty."
        ),
    )


TRIAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_triage_report",
        "description": "Submit the structured SRE incident diagnosis and remediation plan.",
        "parameters": {
            "type": "object",
            "properties": {
                "root_cause": {"type": "string"},
                "confidence": {"type": "string"},
                "recommended_steps": {"type": "array", "items": {"type": "string"}},
                "avoid_steps": {"type": "array", "items": {"type": "string"}},
                "past_incident_refs": {"type": "array", "items": {"type": "string"}},
                "memory_impact_note": {"type": "string"},
            },
            "required": [
                "root_cause",
                "confidence",
                "recommended_steps",
                "avoid_steps",
                "past_incident_refs",
                "memory_impact_note",
            ],
        },
    },
}


def extract_json_object(raw: str) -> dict[str, Any]:
    cleaned = THINK_BLOCK.sub("", raw or "").strip()
    cleaned = FENCE_BLOCK.sub("", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(cleaned[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Model response did not contain a valid JSON object.")


class GroqLLMClient:
    """Groq client with tool-calling, JSON-mode recovery, and model fallback."""

    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.groq_api_key.strip())

    def _candidate_models(self, requested_model: str | None) -> list[str]:
        candidates: list[str] = []
        for m in [requested_model, self.settings.groq_model, *(x["id"] for x in AVAILABLE_GROQ_MODELS)]:
            if m and m not in candidates:
                candidates.append(m)
        return candidates

    async def _post_with_model_fallback(
        self,
        client: httpx.AsyncClient,
        url: str,
        headers: dict[str, str],
        payload_builder,
        requested_model: str | None,
    ) -> tuple[httpx.Response, str]:
        last_resp: httpx.Response | None = None
        for model_name in self._candidate_models(requested_model):
            resp = await client.post(url, headers=headers, json=payload_builder(model_name))
            last_resp = resp
            if resp.status_code == 404 and "model_not_found" in resp.text:
                logger.warning("Groq model %s unavailable, trying next fallback.", model_name)
                continue
            return resp, model_name
        assert last_resp is not None
        return last_resp, self.settings.groq_model

    async def generate_triage(
        self, system_prompt: str, user_prompt: str, model: str | None = None
    ) -> tuple[TriageReport, bool, str]:
        """Returns (TriageReport, recovery_used, model_used)."""
        if not self.is_configured:
            raise RuntimeError("GROQ_API_KEY is not configured in backend/.env.")

        headers = {
            "Authorization": f"Bearer {self.settings.groq_api_key.strip()}",
            "Content-Type": "application/json",
        }
        url = f"{self.settings.groq_base_url.rstrip('/')}/chat/completions"

        async with httpx.AsyncClient(timeout=45.0) as client:
            # Attempt 1: Tool calling
            try:
                resp, used_model = await self._post_with_model_fallback(
                    client,
                    url,
                    headers,
                    lambda m: {
                        "model": m,
                        "temperature": 0.2,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        "tools": [TRIAGE_TOOL],
                        "tool_choice": {"type": "function", "function": {"name": "submit_triage_report"}},
                    },
                    model,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    message = data["choices"][0]["message"]
                    tool_calls = message.get("tool_calls") or []
                    if tool_calls:
                        raw_args = tool_calls[0]["function"]["arguments"]
                        parsed = extract_json_object(raw_args) if isinstance(raw_args, str) else raw_args
                        return TriageReport.model_validate(parsed), False, used_model
                    if message.get("content"):
                        parsed = extract_json_object(message["content"])
                        return TriageReport.model_validate(parsed), True, used_model
                else:
                    logger.warning("Groq tool call returned %s: %s", resp.status_code, resp.text[:300])
            except Exception as exc:  # noqa: BLE001
                logger.warning("Groq tool call attempt failed, falling back to JSON mode: %s", exc)

            # Attempt 2: Recovery via strict JSON mode
            resp2, used_model2 = await self._post_with_model_fallback(
                client,
                url,
                headers,
                lambda m: {
                    "model": m,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                f"{system_prompt}\n\n"
                                "Return ONLY a valid JSON object with keys: "
                                "root_cause (string), confidence (string), recommended_steps (string[]), "
                                "avoid_steps (string[]), past_incident_refs (string[]), memory_impact_note (string)."
                            ),
                        },
                        {"role": "user", "content": user_prompt},
                    ],
                },
                model,
            )
            if resp2.status_code >= 400:
                raise RuntimeError(f"Groq API error ({resp2.status_code}): {resp2.text[:300]}")
            data2 = resp2.json()
            content = data2["choices"][0]["message"].get("content") or ""
            parsed2 = extract_json_object(content)
            return TriageReport.model_validate(parsed2), True, used_model2

    async def generate_followup(
        self, system_prompt: str, messages: list[dict[str, str]], model: str | None = None
    ) -> tuple[FollowupReply, str]:
        if not self.is_configured:
            raise RuntimeError("GROQ_API_KEY is not configured in backend/.env.")

        headers = {
            "Authorization": f"Bearer {self.settings.groq_api_key.strip()}",
            "Content-Type": "application/json",
        }
        url = f"{self.settings.groq_base_url.rstrip('/')}/chat/completions"

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp, used_model = await self._post_with_model_fallback(
                client,
                url,
                headers,
                lambda m: {
                    "model": m,
                    "temperature": 0.25,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                f"{system_prompt}\n\n"
                                "Return ONLY a valid JSON object with keys: "
                                "answer (string, Markdown formatted for readability) and "
                                "learned_preference (string: extract any standing team preference, rule, "
                                "or tooling instruction stated by the user, or empty string if none)."
                            ),
                        },
                        *messages,
                    ],
                },
                model,
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Groq API error ({resp.status_code}): {resp.text[:300]}")
            content = resp.json()["choices"][0]["message"].get("content") or ""
            try:
                parsed = extract_json_object(content)
                return FollowupReply.model_validate(parsed), used_model
            except Exception:  # noqa: BLE001
                cleaned = THINK_BLOCK.sub("", content).strip()
                return FollowupReply(answer=cleaned, learned_preference=""), used_model
