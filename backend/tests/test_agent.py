import tempfile
import unittest
from pathlib import Path

from app.agent import IncidentTriageAgent
from app.incidents import IncidentStore
from app.llm import FollowupReply, TriageReport, extract_json_object
from app.memory import MemoryContext, RecalledMemory


class FakeMemoryService:
    is_configured = True
    bank_id = "test-bank"

    def __init__(self):
        self.retained_calls = []
        self.preference_calls = []

    async def recall_and_reflect(self, service: str, title: str, error_log: str) -> MemoryContext:
        return MemoryContext(
            used_hindsight=True,
            recalled=[
                RecalledMemory(
                    text="INC-041: Restarting checkout-api failed; bumping REDIS_MAX_CONNECTIONS to 256 fixed it.",
                    memory_type="experience",
                    tags=[service, "sev-1"],
                )
            ],
            reflection="Avoid pod restarts; flush idle Redis sockets and set REDIS_MAX_CONNECTIONS=256.",
            reflection_facts=["INC-041 resolved in 4 mins via helm upgrade."],
        )

    async def retain_lesson(self, **kwargs):
        self.retained_calls.append(kwargs)
        return True, None

    async def retain_preference(self, **kwargs):
        self.preference_calls.append(kwargs)
        return True, None


class FakeLLMClient:
    is_configured = True

    def __init__(self):
        self.prompts = []

    async def generate_triage(self, system_prompt: str, user_prompt: str, model: str | None = None):
        self.prompts.append((system_prompt, user_prompt))
        if "DISABLED" in user_prompt:
            return (
                TriageReport(
                    root_cause="Unknown connection issue",
                    confidence="Low",
                    recommended_steps=["Check server logs", "Restart the service"],
                    avoid_steps=[],
                    past_incident_refs=[],
                    memory_impact_note="Stateless mode: no past memory used.",
                ),
                False,
                model or "openai/gpt-oss-120b",
            )
        return (
            TriageReport(
                root_cause="Redis max_connections=64 exhausted during billing-cron",
                confidence="High (matches INC-041)",
                recommended_steps=["Flush idle Redis sockets", "Set REDIS_MAX_CONNECTIONS=256"],
                avoid_steps=["Do not rolling-restart checkout-api pods"],
                past_incident_refs=["INC-041"],
                memory_impact_note="Recalled INC-041 and skipped pod restart.",
            ),
            False,
            model or "openai/gpt-oss-120b",
        )

    async def generate_followup(self, system_prompt: str, messages: list[dict[str, str]], model: str | None = None):
        return (
            FollowupReply(
                answer="Use `argocd app sync checkout-api` instead of raw kubectl.",
                learned_preference="Always use ArgoCD CLI instead of raw kubectl in production.",
            ),
            model or "openai/gpt-oss-120b",
        )


class AgentFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = IncidentStore(Path(self.tmp.name) / "test.db")
        self.memory = FakeMemoryService()
        self.llm = FakeLLMClient()
        self.agent = IncidentTriageAgent(self.store, self.memory, self.llm)

    def tearDown(self):
        self.tmp.cleanup()

    def test_extract_json_strips_think_and_fences(self):
        raw = "<think>reasoning here</think>\n```json\n{\"root_cause\": \"OOM\", \"confidence\": \"High\"}\n```"
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["root_cause"], "OOM")

    async def test_triage_before_after_followup_and_resolve_learning(self):
        inc = self.store.create_incident(
            service="checkout-api",
            severity="SEV-1",
            title="Redis ConnectionPoolExhausted",
            error_log="Max connections (64) exhausted",
        )

        off_result = await self.agent.triage(inc["id"], use_memory=False)
        self.assertFalse(off_result["incident"]["used_memory"])
        self.assertEqual(off_result["incident"]["diagnosis"]["past_incident_refs"], [])

        on_result = await self.agent.triage(inc["id"], use_memory=True)
        self.assertTrue(on_result["incident"]["used_memory"])
        self.assertEqual(on_result["incident"]["diagnosis"]["past_incident_refs"], ["INC-041"])
        self.assertEqual(len(on_result["incident"]["recalled_memories"]), 1)

        followup = await self.agent.chat_followup(
            inc["id"],
            message="Remember we always use ArgoCD instead of raw kubectl.",
            use_memory=True,
        )
        self.assertIn("ArgoCD", followup["learned_preference"])
        self.assertEqual(len(self.memory.preference_calls), 1)

        resolved = await self.agent.resolve_and_learn(
            inc["id"],
            worked_fix="Set REDIS_MAX_CONNECTIONS=256",
            failed_attempts="Pod restart failed",
            postmortem_note="Always flush idle sockets first",
            resolved_by="Test SRE",
        )
        self.assertTrue(resolved["retained_in_hindsight"])
        self.assertEqual(resolved["incident"]["status"], "resolved")
        self.assertEqual(len(self.memory.retained_calls), 1)
        self.assertEqual(self.memory.retained_calls[0]["document_id"], inc["code"])


if __name__ == "__main__":
    unittest.main()
