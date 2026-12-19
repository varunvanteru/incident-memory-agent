# Kestrel SRE — Engineering & DevOps Agent with Hindsight Memory

An AI-powered **Incident Response & DevOps Pipeline Agent** built for **HackwithHyderabad 4.0** using **Hindsight** (`hindsight-client`) and **Groq** (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`).

Instead of giving stateless, generic advice that forgets yesterday's outages, Kestrel SRE remembers past incidents, recalls what fixes worked vs. failed, predicts CI/CD deploy risks, and adapts to your engineering team's preferences over time.

---

## Architecture

```
React + TypeScript (Vite :5174, Light & Dark Modes)
        │  /api proxy
        ▼
FastAPI Backend (:8001)
   ├── HindsightMemoryService (backend/app/memory.py)
   │      ├── acreate_bank  → Configures SRE memory & extraction missions
   │      ├── arecall       → Retrieves relevant past incidents & rules
   │      ├── areflect      → Synthesizes proven fixes & failed attempts to avoid
   │      └── aretain       → Stores resolved post-mortems & learned team rules
   ├── GroqLLMClient (backend/app/llm.py)
   │      └── Tool calling (submit_triage_report) + strict JSON fallback + model fallback
   └── IncidentStore (backend/app/incidents.py)
          └── SQLite persistence for active/resolved incidents & memory timeline
```

---

## How Hindsight Memory Powers the Agent

1. **Dedicated SRE Memory Bank (`acreate_bank`):** Configures `sre-prod-team` with domain missions (`retain_mission`, `observations_mission`, `reflect_mission`) so Hindsight extracts root causes, deploy triggers, working commands, failed actions, and team guardrails.
2. **Pre-Triage Retrieval & Synthesis (`arecall` + `areflect`):** Before diagnosing an alert or PR diff, the agent pulls past matching incidents and synthesizes a team-grounded brief—highlighting **what worked** and explicitly flagging **what failed before** (e.g., *"Rolling-restarting `checkout-api` caused cascading pool exhaustion in INC-041"*).
3. **Before vs. After Comparison:** Supports running **Stateless Baseline (`use_memory=false`)** vs. **Hindsight Memory (`use_memory=true`)** side-by-side on the same incident.
4. **Continuous Learning (`aretain`):**
   - **Post-Mortem Learning:** Resolving an incident retains what fixed it, what failed, and the operational guardrail.
   - **Preference Adaptation:** Follow-up chats automatically detect standing team rules (e.g., *"Always use ArgoCD CLI instead of raw kubectl"*) and retain them in Hindsight for future interactions.

---

## Function-Calling & Error Resilience

In `backend/app/llm.py`, `GroqLLMClient`:
- Invokes structured tool calling (`submit_triage_report`) first.
- Automatically recovers from `tool_use_failed` or malformed payloads by retrying in strict `json_object` mode and stripping `<think>` tags before Pydantic validation.
- Automatically falls back across active Groq models (`openai/gpt-oss-120b`, `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`) if a configured model returns `404 model_not_found`.

---

## Quick Start (PowerShell)

### 1. Backend setup
```powershell
cd backend
python -m venv ..\.venv
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```
Edit `backend/.env` and set:
- `HINDSIGHT_API_KEY` (from https://ui.hindsight.vectorize.io)
- `GROQ_API_KEY` (from https://console.groq.com/keys)

Start the backend:
```powershell
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 2. Frontend setup
```powershell
cd frontend
npm install
npm run dev
```
Open **http://127.0.0.1:5174/**.

### 3. Run unit tests & build check
```powershell
# Backend unit tests
cd backend
..\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Frontend TypeScript check & production build
cd ..\frontend
npm run build
```

---

## 60-Second Demo Flow
1. Switch between **Dark Mode** and **Light Mode** in the top bar.
2. Click **Load History** to seed 8 realistic historical Engineering & DevOps post-mortems into Hindsight.
3. Click **`checkout-api: Redis Pool Exhausted`**:
   - Run **Run Baseline (No Memory)** → generic textbook checklist.
   - Run **Analyze with Hindsight** → cites `INC-041` & `INC-048`, warns against pod restarts, and gives the proven Redis fix. Toggle **Before (No Memory)** vs **After (Hindsight)** to compare.
4. Send a follow-up in chat: *"Remember we always use ArgoCD CLI instead of raw kubectl for rollbacks"* → Hindsight learns and retains the rule live.
5. Trigger **`search-indexer: Pod OOMKilled (137)`**, resolve it via **Resolve & Teach**, and re-trigger to watch the agent immediately apply the newly learned fix.
