from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.agent import IncidentTriageAgent
from app.config import AVAILABLE_GROQ_MODELS, get_settings
from app.incidents import DEMO_ALERT_PRESETS, IncidentStore
from app.llm import GroqLLMClient
from app.memory import HindsightMemoryService
from app.seed import seed_historical_incidents

settings = get_settings()
store = IncidentStore(settings.resolved_db_path())
memory_service = HindsightMemoryService(settings)
llm_client = GroqLLMClient(settings)
agent = IncidentTriageAgent(store, memory_service, llm_client)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await memory_service.aclose()


app = FastAPI(title="Incident & DevOps Memory Agent", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CreateIncidentRequest(BaseModel):
    service: str = Field(..., min_length=1, max_length=80)
    severity: str = Field(default="SEV-2", pattern=r"^SEV-[1-4]$")
    title: str = Field(..., min_length=3, max_length=240)
    error_log: str = Field(..., min_length=5, max_length=8000)
    deploy_sha: str = Field(default="", max_length=120)


class TriageRequest(BaseModel):
    use_memory: bool = True
    model: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=2, max_length=4000)
    use_memory: bool = True
    model: str | None = None


class ResolveIncidentRequest(BaseModel):
    worked_fix: str = Field(..., min_length=3, max_length=3000)
    failed_attempts: str = Field(default="", max_length=3000)
    postmortem_note: str = Field(default="", max_length=3000)
    resolved_by: str = Field(default="On-Call SRE", max_length=120)


class ReflectRequest(BaseModel):
    query: str = Field(..., min_length=3, max_length=1000)


class PreferenceRequest(BaseModel):
    service: str = Field(default="all-services", min_length=1, max_length=80)
    preference_text: str = Field(..., min_length=5, max_length=1000)
    author: str = Field(default="Engineering Lead", max_length=120)


class SeedRequest(BaseModel):
    force_hindsight: bool = False


@app.get("/api/health")
async def health():
    incidents = store.list_incidents()
    seeded_count = sum(1 for i in incidents if i["origin"] == "seeded")
    events_count = len(store.list_memory_events(limit=100))
    return {
        "status": "ok",
        "hindsight_configured": memory_service.is_configured,
        "hindsight_bank_id": memory_service.bank_id,
        "groq_configured": llm_client.is_configured,
        "groq_model": settings.groq_model,
        "available_models": AVAILABLE_GROQ_MODELS,
        "incident_count": len(incidents),
        "seeded_count": seeded_count,
        "memory_events_count": events_count,
    }


@app.get("/api/incidents/presets")
async def list_presets():
    return {"presets": DEMO_ALERT_PRESETS}


@app.get("/api/incidents")
async def list_incidents():
    return {"incidents": store.list_incidents()}


@app.post("/api/incidents")
async def create_incident(req: CreateIncidentRequest):
    inc = store.create_incident(
        service=req.service.strip(),
        severity=req.severity,
        title=req.title.strip(),
        error_log=req.error_log.strip(),
        deploy_sha=req.deploy_sha.strip(),
        origin="live",
    )
    return {"incident": inc}


@app.post("/api/incidents/{incident_id}/triage")
async def triage_incident(incident_id: str, req: TriageRequest):
    try:
        return await agent.triage(incident_id, use_memory=req.use_memory, model=req.model)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Triage failed: {exc}") from exc


@app.post("/api/incidents/{incident_id}/chat")
async def chat_incident(incident_id: str, req: ChatRequest):
    try:
        return await agent.chat_followup(
            incident_id,
            message=req.message.strip(),
            use_memory=req.use_memory,
            model=req.model,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Follow-up chat failed: {exc}") from exc


@app.post("/api/incidents/{incident_id}/resolve")
async def resolve_incident(incident_id: str, req: ResolveIncidentRequest):
    try:
        return await agent.resolve_and_learn(
            incident_id,
            worked_fix=req.worked_fix,
            failed_attempts=req.failed_attempts,
            postmortem_note=req.postmortem_note,
            resolved_by=req.resolved_by,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Resolve failed: {exc}") from exc


@app.get("/api/memory/events")
async def list_memory_events(limit: int = 40):
    return {"events": store.list_memory_events(limit=min(max(limit, 1), 100))}


@app.post("/api/memory/reflect")
async def reflect_memory(req: ReflectRequest):
    result = await memory_service.custom_reflect(req.query.strip())
    if result["ok"]:
        store.add_memory_event(
            incident_code="ASK",
            event_type="reflected",
            summary=f"Queried Hindsight: {req.query.strip()[:100]}",
            details={"answer": result["answer"][:260]},
        )
    return result


@app.post("/api/memory/preference")
async def save_preference(req: PreferenceRequest):
    doc_id = f"PREF-{req.service.strip()}-{abs(hash(req.preference_text)) % 100000}"
    ok, err = await memory_service.retain_preference(
        document_id=doc_id,
        service=req.service.strip(),
        preference_text=req.preference_text.strip(),
        author=req.author.strip(),
    )
    if ok:
        store.add_memory_event(
            incident_code="RULE",
            event_type="retained",
            summary=f"Saved team rule ({req.service.strip()}): {req.preference_text.strip()[:110]}",
            details={"service": req.service.strip(), "rule": req.preference_text.strip()},
        )
    return {"ok": ok, "error": err}


@app.post("/api/seed")
async def seed_data(req: SeedRequest | None = None):
    force = req.force_hindsight if req else False
    return await seed_historical_incidents(store, memory_service, force_hindsight=force)
