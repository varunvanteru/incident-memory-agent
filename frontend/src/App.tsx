import { useEffect, useMemo, useState } from "react";
import { api } from "./api";
import type { AlertPreset, Diagnosis, HealthStatus, Incident, MemoryEvent, ReflectResult } from "./types";

type ActiveView = "home" | "incident" | "memory" | "curve";
type ThemeMode = "dark" | "light";

const SERVICES = ["all", "checkout-api", "payments-worker", "auth-gateway", "inventory-api", "search-indexer"];

const SUGGESTED_MEMORY_QUERIES = [
  "What fixes repeatedly failed on checkout-api?",
  "What are our team's rules for payments-worker deadlocks?",
  "Which services must never be rolling-restarted?",
  "What deploy changes caused regressions in inventory-api?",
];

function formatRelative(iso: string): string {
  const mins = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  return `${Math.floor(hrs / 24)}d ago`;
}

function inferServiceFromText(text: string): string {
  const low = text.toLowerCase();
  for (const svc of SERVICES) {
    if (svc !== "all" && low.includes(svc)) return svc;
  }
  if (low.includes("redis") || low.includes("checkout")) return "checkout-api";
  if (low.includes("deadlock") || low.includes("stripe") || low.includes("ledger")) return "payments-worker";
  if (low.includes("jwks") || low.includes("oauth") || low.includes("502")) return "auth-gateway";
  if (low.includes("sku") || low.includes("inventory") || low.includes("pr #")) return "inventory-api";
  if (low.includes("oom") || low.includes("indexer") || low.includes("137")) return "search-indexer";
  return "checkout-api";
}

export default function App() {
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const saved = localStorage.getItem("outagevault-theme");
    return saved === "light" ? "light" : "dark";
  });
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [activeView, setActiveView] = useState<ActiveView>("home");

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [presets, setPresets] = useState<AlertPreset[]>([]);
  const [incidents, setIncidents] = useState<Incident[]>([]);
  const [events, setEvents] = useState<MemoryEvent[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [serviceFilter, setServiceFilter] = useState("all");

  const [useMemory, setUseMemory] = useState(true);
  const [selectedModel, setSelectedModel] = useState("openai/gpt-oss-120b");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Hero composer inputs
  const [heroInput, setHeroInput] = useState("");
  const [heroService, setHeroService] = useState("auto");
  const [heroSeverity, setHeroSeverity] = useState("SEV-2");

  // Follow-up composer inside active incident
  const [followupInput, setFollowupInput] = useState("");

  // Before/After cache per incident
  const [compareCache, setCompareCache] = useState<Record<string, { memory?: Diagnosis; stateless?: Diagnosis }>>({});
  const [compareMode, setCompareMode] = useState<"memory" | "stateless">("memory");
  const [checkedSteps, setCheckedSteps] = useState<Record<string, boolean>>({});

  // Resolve modal
  const [resolveOpen, setResolveOpen] = useState(false);
  const [workedFix, setWorkedFix] = useState("");
  const [failedAttempts, setFailedAttempts] = useState("");
  const [postmortemNote, setPostmortemNote] = useState("");
  const [resolvedBy, setResolvedBy] = useState("On-Call SRE");

  // Memory Bank view state
  const [reflectQuery, setReflectQuery] = useState(SUGGESTED_MEMORY_QUERIES[0]);
  const [reflectResult, setReflectResult] = useState<ReflectResult | null>(null);
  const [ruleService, setRuleService] = useState("checkout-api");
  const [ruleText, setRuleText] = useState("");

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("outagevault-theme", theme);
  }, [theme]);

  async function refreshAll(preferId?: string) {
    const [h, p, incRes, evRes] = await Promise.all([
      api.health(),
      api.presets(),
      api.listIncidents(),
      api.memoryEvents(),
    ]);
    setHealth(h);
    if (h.groq_model && !selectedModel) setSelectedModel(h.groq_model);
    setPresets(p.presets);
    setIncidents(incRes.incidents);
    setEvents(evRes.events);
    if (preferId) {
      setSelectedId(preferId);
      setActiveView("incident");
    }
  }

  useEffect(() => {
    refreshAll().catch((e) => setError(e.message));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const filteredIncidents = useMemo(() => {
    if (serviceFilter === "all") return incidents;
    return incidents.filter((i) => i.service === serviceFilter);
  }, [incidents, serviceFilter]);

  const selectedIncident = useMemo(
    () => incidents.find((i) => i.id === selectedId) || null,
    [incidents, selectedId]
  );

  useEffect(() => {
    if (!selectedIncident) return;
    setWorkedFix(selectedIncident.resolution_worked || "");
    setFailedAttempts(selectedIncident.resolution_failed || "");
    setPostmortemNote(selectedIncident.postmortem_note || "");
    setCompareMode(selectedIncident.used_memory ? "memory" : "stateless");
    if (selectedIncident.diagnosis) {
      setCompareCache((prev) => ({
        ...prev,
        [selectedIncident.id]: {
          ...prev[selectedIncident.id],
          [selectedIncident.used_memory ? "memory" : "stateless"]: selectedIncident.diagnosis!,
        },
      }));
    }
  }, [selectedIncident?.id]);

  async function handleSeed() {
    setError(null);
    setNotice(null);
    setBusy("seed");
    try {
      const res = await api.seed(true);
      await refreshAll();
      setNotice(`Synced ${res.total_templates} Engineering & DevOps post-mortems into Hindsight.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function runCreateAndTriage(payload: {
    service: string;
    severity: string;
    title: string;
    error_log: string;
    deploy_sha?: string;
  }) {
    setError(null);
    setNotice(null);
    setBusy("triage");
    try {
      const created = await api.createIncident(payload);
      const triaged = await api.triageIncident(created.incident.id, useMemory, selectedModel);
      if (triaged.incident.diagnosis) {
        setCompareCache((prev) => ({
          ...prev,
          [triaged.incident.id]: {
            ...prev[triaged.incident.id],
            [useMemory ? "memory" : "stateless"]: triaged.incident.diagnosis!,
          },
        }));
      }
      setCompareMode(useMemory ? "memory" : "stateless");
      await refreshAll(triaged.incident.id);
      if (triaged.memory_error) {
        setNotice(`Hindsight warning: ${triaged.memory_error}`);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function handleHeroSubmit(e: React.FormEvent) {
    e.preventDefault();
    const raw = heroInput.trim();
    if (!raw) return;
    const svc = heroService === "auto" ? inferServiceFromText(raw) : heroService;
    const firstLine = raw.split(/\r?\n/)[0].slice(0, 120);
    setHeroInput("");
    await runCreateAndTriage({
      service: svc,
      severity: heroSeverity,
      title: firstLine.length >= 6 ? firstLine : `${svc} production alert`,
      error_log: raw,
    });
  }

  async function handleRunPreset(p: AlertPreset) {
    await runCreateAndTriage({
      service: p.service,
      severity: p.severity,
      title: p.title,
      error_log: p.error_log,
      deploy_sha: p.deploy_sha,
    });
  }

  async function handleRetriage(memoryOn: boolean) {
    if (!selectedIncident) return;
    setError(null);
    setNotice(null);
    setBusy(memoryOn ? "triage-on" : "triage-off");
    try {
      const res = await api.triageIncident(selectedIncident.id, memoryOn, selectedModel);
      if (res.incident.diagnosis) {
        setCompareCache((prev) => ({
          ...prev,
          [res.incident.id]: {
            ...prev[res.incident.id],
            [memoryOn ? "memory" : "stateless"]: res.incident.diagnosis!,
          },
        }));
      }
      setCompareMode(memoryOn ? "memory" : "stateless");
      await refreshAll(res.incident.id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function handleFollowupSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedIncident || !followupInput.trim()) return;
    const msg = followupInput.trim();
    setFollowupInput("");
    setError(null);
    setBusy("chat");
    try {
      const res = await api.chatIncident(selectedIncident.id, msg, useMemory, selectedModel);
      await refreshAll(res.incident.id);
      if (res.learned_preference) {
        setNotice(`Learned and saved team rule to Hindsight: "${res.learned_preference}"`);
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function handleResolveSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedIncident) return;
    setError(null);
    setBusy("resolve");
    try {
      const res = await api.resolveIncident(selectedIncident.id, {
        worked_fix: workedFix,
        failed_attempts: failedAttempts,
        postmortem_note: postmortemNote,
        resolved_by: resolvedBy,
      });
      setResolveOpen(false);
      await refreshAll(res.incident.id);
      setNotice(
        res.retained_in_hindsight
          ? `${res.incident.code} resolved — lesson retained in Hindsight for future incidents.`
          : `${res.incident.code} resolved locally.`
      );
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function handleReflect(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy("reflect");
    try {
      const res = await api.reflect(reflectQuery);
      setReflectResult(res);
      await refreshAll();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function handleSaveRule(e: React.FormEvent) {
    e.preventDefault();
    if (!ruleText.trim()) return;
    setError(null);
    setBusy("rule");
    try {
      const res = await api.savePreference(ruleService, ruleText.trim());
      if (res.ok) {
        setNotice(`Team rule saved to Hindsight for ${ruleService}.`);
        setRuleText("");
        await refreshAll();
      } else {
        setError(res.error || "Could not save rule.");
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const cached = selectedIncident ? compareCache[selectedIncident.id] : undefined;
  const hasComparison = Boolean(cached?.memory && cached?.stateless);
  const activeDiagnosis: Diagnosis | null = useMemo(() => {
    if (!selectedIncident) return null;
    if (compareMode === "memory" && cached?.memory) return cached.memory;
    if (compareMode === "stateless" && cached?.stateless) return cached.stateless;
    return selectedIncident.diagnosis;
  }, [selectedIncident, cached, compareMode]);

  const isShowingMemory =
    compareMode === "memory"
      ? Boolean(cached?.memory || selectedIncident?.used_memory)
      : !cached?.stateless && Boolean(selectedIncident?.used_memory);

  const models = health?.available_models || [
    { id: "openai/gpt-oss-120b", label: "GPT-OSS 120B", tier: "Flagship" },
    { id: "qwen/qwen3.8-27b", label: "Qwen 3.8 27B", tier: "Balanced" },
    { id: "openai/gpt-oss-20b", label: "GPT-OSS 20B", tier: "Fast" },
  ];

  return (
    <div className="shell">
      {/* Left Collapsible Sidebar (Kimi / Z.ai Layout) */}
      <aside className={`sidebar ${sidebarCollapsed ? "collapsed" : ""}`}>
        <div className="sidebar-top">
          <div className="brand-lockup">
            <div className="brand-icon">OV</div>
            <span>OutageVault</span>
          </div>
          <button
            type="button"
            className="icon-btn"
            title="Collapse sidebar"
            onClick={() => setSidebarCollapsed(true)}
          >
            ◧
          </button>
        </div>

        <nav className="sidebar-nav">
          <button
            type="button"
            className={`nav-item ${activeView === "home" ? "active" : ""}`}
            onClick={() => setActiveView("home")}
          >
            <span>＋</span>
            <span>New Triage</span>
          </button>
          <button
            type="button"
            className={`nav-item ${activeView === "memory" ? "active" : ""}`}
            onClick={() => setActiveView("memory")}
          >
            <span>◈</span>
            <span>Memory Bank</span>
            <span className="nav-badge">{events.length}</span>
          </button>
          <button
            type="button"
            className={`nav-item ${activeView === "curve" ? "active" : ""}`}
            onClick={() => setActiveView("curve")}
          >
            <span>↗</span>
            <span>Learning Curve</span>
          </button>
        </nav>

        <div className="sidebar-section-label">Services</div>
        <div className="service-chips">
          {SERVICES.map((svc) => (
            <button
              key={svc}
              type="button"
              className={`service-pill ${serviceFilter === svc ? "active" : ""}`}
              onClick={() => setServiceFilter(svc)}
            >
              {svc === "all" ? "All" : svc}
            </button>
          ))}
        </div>

        <div className="sidebar-section-label">Recents ({filteredIncidents.length})</div>
        <div className="recents-list">
          {filteredIncidents.map((inc) => (
            <button
              key={inc.id}
              type="button"
              className={`recent-item ${activeView === "incident" && selectedId === inc.id ? "active" : ""}`}
              onClick={() => {
                setSelectedId(inc.id);
                setActiveView("incident");
              }}
            >
              <span className={`sev-dot ${inc.severity.toLowerCase()}`} />
              <span className="recent-title">{inc.title}</span>
              <span style={{ fontSize: 11, color: inc.status === "resolved" ? "var(--green)" : "var(--amber)" }}>
                {inc.status === "resolved" ? "✓" : "•"}
              </span>
            </button>
          ))}
        </div>

        <div className="sidebar-footer">
          <div className="user-badge">
            <div className="avatar-circle">SR</div>
            <span style={{ fontWeight: 500, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
              {health?.hindsight_bank_id || "sre-prod-team"}
            </span>
          </div>
          <span className="free-pill">Hindsight</span>
        </div>
      </aside>

      {/* Main Stage */}
      <div className="stage">
        <header className="topbar">
          <div className="topbar-left">
            {sidebarCollapsed && (
              <button
                type="button"
                className="icon-btn"
                title="Expand sidebar"
                onClick={() => setSidebarCollapsed(false)}
              >
                ◧
              </button>
            )}
            <span className="crumb">
              {activeView === "home" && "Engineering & DevOps Agent"}
              {activeView === "memory" && "Hindsight Memory Bank"}
              {activeView === "curve" && "Agent Learning Curve"}
              {activeView === "incident" &&
                selectedIncident &&
                `${selectedIncident.code} · ${selectedIncident.service}`}
            </span>
          </div>

          <div className="topbar-right">
            <span className="pill-btn" style={{ cursor: "default" }}>
              <span className={`dot ${health?.hindsight_configured ? "ok" : "warn"}`} />
              Hindsight
              <span className={`dot ${health?.groq_configured ? "ok" : "warn"}`} style={{ marginLeft: 4 }} />
              Groq
            </span>

            {activeView === "incident" && selectedIncident && (
              <button
                type="button"
                className={`pill-btn ${drawerOpen ? "active" : ""}`}
                onClick={() => setDrawerOpen((v) => !v)}
              >
                Memory Context ({selectedIncident.recalled_memories.length})
              </button>
            )}

            <button
              type="button"
              className="pill-btn"
              onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
              title="Switch Light / Dark theme"
            >
              {theme === "dark" ? "☀ Light" : "☾ Dark"}
            </button>

            <button type="button" className="pill-cta" disabled={busy !== null} onClick={handleSeed}>
              {busy === "seed" ? "Syncing..." : health?.seeded_count ? "Re-sync History" : "Load History"}
            </button>
          </div>
        </header>

        {error && (
          <div className="toast error">
            <span>{error}</span>
            <button type="button" className="icon-btn" onClick={() => setError(null)}>
              ✕
            </button>
          </div>
        )}
        {notice && (
          <div className="toast info">
            <span>{notice}</span>
            <button type="button" className="icon-btn" onClick={() => setNotice(null)}>
              ✕
            </button>
          </div>
        )}

        <div className="stage-body">
          <div className="canvas-scroll">
            {/* HOME VIEW — Z.ai Light + Kimi Dark Hero */}
            {activeView === "home" && (
              <div className="hero-wrap">
                <div className="hero-heading">
                  <h1 className="hero-title">Resolve outages faster with memory</h1>
                  <p className="hero-subtitle">
                    Remembers past incidents, avoids fixes that failed, and learns your team’s DevOps preferences.
                  </p>
                </div>

                {/* 4 Z.ai-style capability cards */}
                <div className="capability-grid">
                  <button
                    type="button"
                    className="cap-card"
                    disabled={busy !== null}
                    onClick={() => presets[0] && handleRunPreset(presets[0])}
                  >
                    <div className="cap-icon">⚡</div>
                    <div className="cap-title">Incident Triage</div>
                    <div className="cap-desc">Diagnose live alerts using past outages and proven runbooks.</div>
                  </button>
                  <button
                    type="button"
                    className="cap-card"
                    disabled={busy !== null}
                    onClick={() => presets[3] && handleRunPreset(presets[3])}
                  >
                    <div className="cap-icon">🛡</div>
                    <div className="cap-title">Deploy Risk Gate</div>
                    <div className="cap-desc">Predict PR and pipeline risks from prior deploy regressions.</div>
                  </button>
                  <button
                    type="button"
                    className="cap-card"
                    onClick={() => setActiveView("curve")}
                  >
                    <div className="cap-icon">📈</div>
                    <div className="cap-title">Learning Curve</div>
                    <div className="cap-desc">See cold-start generic output evolve into team mastery.</div>
                  </button>
                  <button
                    type="button"
                    className="cap-card"
                    onClick={() => setActiveView("memory")}
                  >
                    <div className="cap-icon">🧠</div>
                    <div className="cap-title">Ask Memory</div>
                    <div className="cap-desc">Query Hindsight across weeks of post-mortems and rules.</div>
                  </button>
                </div>

                {/* Centered Command Composer */}
                <div className="composer-shell">
                  <form onSubmit={handleHeroSubmit}>
                    <div className="composer-box">
                      <textarea
                        className="composer-textarea"
                        value={heroInput}
                        onChange={(e) => setHeroInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !e.shiftKey) {
                            e.preventDefault();
                            if (heroInput.trim() && busy === null) {
                              handleHeroSubmit(e);
                            }
                          }
                        }}
                        placeholder="Paste a production error log, stack trace, or CI/CD deploy diff—or pick a scenario below..."
                      />
                      <div className="composer-bar">
                        <div className="composer-tools">
                          <select
                            className="select-pill"
                            value={heroService}
                            onChange={(e) => setHeroService(e.target.value)}
                          >
                            <option value="auto">Service: Auto-detect</option>
                            {SERVICES.filter((s) => s !== "all").map((s) => (
                              <option key={s} value={s}>
                                {s}
                              </option>
                            ))}
                          </select>

                          <select
                            className="select-pill"
                            value={heroSeverity}
                            onChange={(e) => setHeroSeverity(e.target.value)}
                          >
                            <option value="SEV-1">SEV-1</option>
                            <option value="SEV-2">SEV-2</option>
                            <option value="SEV-3">SEV-3</option>
                          </select>

                          <button
                            type="button"
                            className={`pill-btn ${useMemory ? "active" : ""}`}
                            onClick={() => setUseMemory((v) => !v)}
                          >
                            {useMemory ? "Hindsight: ON" : "Stateless: OFF"}
                          </button>

                          <select
                            className="select-pill"
                            value={selectedModel}
                            onChange={(e) => setSelectedModel(e.target.value)}
                          >
                            {models.map((m) => (
                              <option key={m.id} value={m.id}>
                                {m.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        <button
                          type="submit"
                          className="send-circle"
                          disabled={!heroInput.trim() || busy !== null}
                          title="Analyze with agent"
                        >
                          {busy === "triage" ? "…" : "↑"}
                        </button>
                      </div>
                    </div>
                  </form>

                  <div className="composer-tray">
                    <span>
                      Memory Bank: <strong>{health?.hindsight_bank_id || "sre-prod-team"}</strong> (
                      {health?.seeded_count ?? 0} seeded post-mortems)
                    </span>
                    <span>Enter to analyze · Shift+Enter for newline</span>
                  </div>
                </div>

                {/* Kimi-style quick scenario chips */}
                <div className="action-pills">
                  {presets.map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      className="action-chip"
                      disabled={busy !== null}
                      onClick={() => handleRunPreset(p)}
                    >
                      <span>{p.category === "DevOps Pipeline" ? "🛡" : "⚡"}</span>
                      <span>{p.label}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* INCIDENT CONVERSATION & TRIAGE VIEW */}
            {activeView === "incident" && selectedIncident && (
              <div className="thread-wrap">
                <div className="thread-header">
                  <div>
                    <div className="meta-chips">
                      <span className={`chip ${selectedIncident.severity.toLowerCase()}`}>
                        {selectedIncident.severity}
                      </span>
                      <span className="chip mono">{selectedIncident.code}</span>
                      <span className="chip mono">{selectedIncident.service}</span>
                      {selectedIncident.deploy_sha && (
                        <span className="chip mono">{selectedIncident.deploy_sha}</span>
                      )}
                      <span className="chip">{formatRelative(selectedIncident.created_at)}</span>
                    </div>
                    <h2 className="thread-title">{selectedIncident.title}</h2>
                  </div>

                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="pill-btn"
                      disabled={busy !== null}
                      onClick={() => handleRetriage(false)}
                    >
                      {busy === "triage-off" ? "Running..." : "Run Baseline (No Memory)"}
                    </button>
                    <button
                      type="button"
                      className="pill-cta"
                      disabled={busy !== null}
                      onClick={() => handleRetriage(true)}
                    >
                      {busy === "triage-on" ? "Analyzing..." : "Analyze with Hindsight"}
                    </button>
                    <button
                      type="button"
                      className="pill-btn"
                      onClick={() => setResolveOpen(true)}
                    >
                      {selectedIncident.status === "resolved" ? "Edit Lesson" : "Resolve & Teach"}
                    </button>
                  </div>
                </div>

                <div className="log-card">
                  <div className="log-card-bar">
                    <span>Incoming Signal / Log</span>
                    <span>{selectedIncident.service}</span>
                  </div>
                  <pre>{selectedIncident.error_log}</pre>
                </div>

                {activeDiagnosis && (
                  <div className={`ai-card ${isShowingMemory ? "memory-active" : ""}`}>
                    <div className="ai-card-head">
                      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                        <span className={`mode-tag ${isShowingMemory ? "memory" : "stateless"}`}>
                          {isShowingMemory ? "◈ Hindsight Memory Active" : "○ Stateless Baseline"}
                        </span>
                        <span className="chip">{activeDiagnosis.confidence}</span>
                      </div>

                      {hasComparison && (
                        <div className="segmented">
                          <button
                            type="button"
                            className={`seg-opt ${compareMode === "stateless" ? "active" : ""}`}
                            onClick={() => setCompareMode("stateless")}
                          >
                            Before (No Memory)
                          </button>
                          <button
                            type="button"
                            className={`seg-opt ${compareMode === "memory" ? "active" : ""}`}
                            onClick={() => setCompareMode("memory")}
                          >
                            After (Hindsight)
                          </button>
                        </div>
                      )}
                    </div>

                    <div style={{ fontSize: 15, fontWeight: 500 }}>{activeDiagnosis.root_cause}</div>

                    {activeDiagnosis.memory_impact_note && (
                      <div className="memory-banner">
                        <div>{activeDiagnosis.memory_impact_note}</div>
                        {activeDiagnosis.past_incident_refs.length > 0 && (
                          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                            {activeDiagnosis.past_incident_refs.map((ref) => (
                              <span key={ref} className="chip mono">
                                {ref}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    <div className={`split-plan ${activeDiagnosis.avoid_steps.length > 0 ? "two" : ""}`}>
                      <div className="plan-box">
                        <div className="plan-label">Recommended Runbook</div>
                        <ul className="checklist">
                          {activeDiagnosis.recommended_steps.map((step, idx) => {
                            const key = `${selectedIncident.id}-${compareMode}-${idx}`;
                            const done = Boolean(checkedSteps[key]);
                            return (
                              <li key={key}>
                                <label className={`check-row ${done ? "done" : ""}`}>
                                  <input
                                    type="checkbox"
                                    checked={done}
                                    onChange={() =>
                                      setCheckedSteps((prev) => ({ ...prev, [key]: !prev[key] }))
                                    }
                                  />
                                  <span>{step}</span>
                                </label>
                              </li>
                            );
                          })}
                        </ul>
                      </div>

                      {activeDiagnosis.avoid_steps.length > 0 && (
                        <div className="plan-box avoid">
                          <div className="plan-label">Avoid (Failed Previously)</div>
                          <ul style={{ margin: 0, paddingLeft: 16, display: "flex", flexDirection: "column", gap: 6 }}>
                            {activeDiagnosis.avoid_steps.map((s, i) => (
                              <li key={i} style={{ fontSize: 13 }}>
                                {s}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  </div>
                )}

                {selectedIncident.status === "resolved" && (
                  <div className="ai-card" style={{ borderColor: "rgba(16, 185, 129, 0.3)" }}>
                    <div className="ai-card-head">
                      <span className="mode-tag" style={{ background: "var(--green-soft)", color: "var(--green)" }}>
                        ✓ Resolved &amp; Retained in Hindsight
                      </span>
                      <span className="chip">{selectedIncident.resolved_by || "On-Call SRE"}</span>
                    </div>
                    <div style={{ fontSize: 13.5 }}>
                      <strong>Proven Fix:</strong> {selectedIncident.resolution_worked}
                    </div>
                    {selectedIncident.resolution_failed && (
                      <div style={{ fontSize: 13.5, color: "var(--text-secondary)" }}>
                        <strong>Failed / Avoid:</strong> {selectedIncident.resolution_failed}
                      </div>
                    )}
                    {selectedIncident.postmortem_note && (
                      <div style={{ fontSize: 13.5, color: "var(--text-secondary)" }}>
                        <strong>Guardrail:</strong> {selectedIncident.postmortem_note}
                      </div>
                    )}
                  </div>
                )}

                {/* Multi-turn Follow-up Chat (Adapts to user preferences!) */}
                {selectedIncident.messages.map((m) => (
                  <div key={m.id} className={`chat-bubble ${m.role}`}>
                    <div>{m.content}</div>
                    {m.learned_preference && (
                      <div className="learned-badge">✓ Learned preference: {m.learned_preference}</div>
                    )}
                  </div>
                ))}

                {/* Sticky-style Follow-up Composer */}
                <form onSubmit={handleFollowupSubmit} className="composer-box">
                  <textarea
                    className="composer-textarea"
                    style={{ minHeight: 42 }}
                    value={followupInput}
                    onChange={(e) => setFollowupInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        if (followupInput.trim() && busy === null) handleFollowupSubmit(e);
                      }
                    }}
                    placeholder="Ask a follow-up or teach a preference (e.g., 'Always give ArgoCD commands instead of raw kubectl')..."
                  />
                  <div className="composer-bar">
                    <div className="composer-tools">
                      <button
                        type="button"
                        className={`pill-btn ${useMemory ? "active" : ""}`}
                        onClick={() => setUseMemory((v) => !v)}
                      >
                        {useMemory ? "Memory: ON" : "Memory: OFF"}
                      </button>
                      <select
                        className="select-pill"
                        value={selectedModel}
                        onChange={(e) => setSelectedModel(e.target.value)}
                      >
                        {models.map((m) => (
                          <option key={m.id} value={m.id}>
                            {m.label}
                          </option>
                        ))}
                      </select>
                    </div>
                    <button
                      type="submit"
                      className="send-circle"
                      disabled={!followupInput.trim() || busy !== null}
                    >
                      {busy === "chat" ? "…" : "↑"}
                    </button>
                  </div>
                </form>
              </div>
            )}

            {/* MEMORY BANK VIEW */}
            {activeView === "memory" && (
              <div className="page-wrap">
                <div>
                  <h2 style={{ margin: 0, fontSize: 22 }}>Hindsight Memory Bank</h2>
                  <p style={{ margin: "4px 0 0", color: "var(--text-secondary)" }}>
                    Query accumulated SRE wisdom with <code>reflect</code> or teach standing team preferences.
                  </p>
                </div>

                <div className="ai-card">
                  <div className="plan-label">Ask Institutional Memory</div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {SUGGESTED_MEMORY_QUERIES.map((q) => (
                      <button
                        key={q}
                        type="button"
                        className="action-chip"
                        onClick={() => setReflectQuery(q)}
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                  <form onSubmit={handleReflect} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                    <textarea
                      rows={3}
                      value={reflectQuery}
                      onChange={(e) => setReflectQuery(e.target.value)}
                      required
                    />
                    <div style={{ display: "flex", justifyContent: "flex-end" }}>
                      <button type="submit" className="pill-cta" disabled={busy !== null}>
                        {busy === "reflect" ? "Reflecting..." : "Query Hindsight"}
                      </button>
                    </div>
                  </form>

                  {reflectResult && (
                    <div className="memory-banner">
                      {reflectResult.error ? (
                        <div style={{ color: "var(--rose)" }}>{reflectResult.error}</div>
                      ) : (
                        <>
                          <div style={{ whiteSpace: "pre-wrap" }}>{reflectResult.answer}</div>
                          {reflectResult.facts.length > 0 && (
                            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                              {reflectResult.facts.map((f, i) => (
                                <li key={i}>{f}</li>
                              ))}
                            </ul>
                          )}
                        </>
                      )}
                    </div>
                  )}
                </div>

                <div className="ai-card">
                  <div className="plan-label">Teach a Standing Team Preference</div>
                  <form onSubmit={handleSaveRule} className="form-row-2">
                    <div className="field">
                      <label>Target Service</label>
                      <select value={ruleService} onChange={(e) => setRuleService(e.target.value)}>
                        <option value="all-services">all-services</option>
                        {SERVICES.filter((s) => s !== "all").map((s) => (
                          <option key={s} value={s}>
                            {s}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label>Engineering Rule / Preference</label>
                      <input
                        value={ruleText}
                        onChange={(e) => setRuleText(e.target.value)}
                        placeholder="e.g., Always provide ArgoCD rollbacks instead of kubectl delete"
                        required
                      />
                    </div>
                    <div style={{ gridColumn: "1 / -1", display: "flex", justifyContent: "flex-end" }}>
                      <button type="submit" className="pill-cta" disabled={busy !== null}>
                        {busy === "rule" ? "Saving..." : "Save Rule to Hindsight"}
                      </button>
                    </div>
                  </form>
                </div>

                <div className="ai-card">
                  <div className="plan-label">Memory Activity Log ({events.length})</div>
                  {events.length === 0 ? (
                    <div style={{ color: "var(--text-muted)" }}>No memory events recorded yet.</div>
                  ) : (
                    events.map((ev) => (
                      <div key={ev.id} className="memory-item">
                        <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12 }}>
                          <span className="chip mono">
                            {ev.event_type.toUpperCase()} · {ev.incident_code}
                          </span>
                          <span style={{ color: "var(--text-muted)" }}>{formatRelative(ev.created_at)}</span>
                        </div>
                        <div>{ev.summary}</div>
                      </div>
                    ))
                  )}
                </div>
              </div>
            )}

            {/* LEARNING CURVE VIEW */}
            {activeView === "curve" && (
              <div className="page-wrap">
                <div>
                  <h2 style={{ margin: 0, fontSize: 22 }}>Agent Learning Curve</h2>
                  <p style={{ margin: "4px 0 0", color: "var(--text-secondary)" }}>
                    How OutageVault evolves from generic cold-start replies to institutional Engineering &amp; DevOps
                    mastery via Hindsight.
                  </p>
                </div>

                <div className="curve-grid">
                  <div className="curve-card">
                    <span className="mode-tag stateless">Interaction 1 · Cold Start</span>
                    <div style={{ fontWeight: 600 }}>Generic Troubleshooting</div>
                    <div style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                      Without Hindsight, the agent guesses standard textbook steps (*"Check logs, restart pods"*)
                      and has no awareness of past failed fixes or deploy risks.
                    </div>
                  </div>
                  <div className="curve-card">
                    <span className="mode-tag" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
                      Interaction 5 · Pattern Recall
                    </span>
                    <div style={{ fontWeight: 600 }}>Cites Past Incidents &amp; Failures</div>
                    <div style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                      After resolving a handful of incidents, Hindsight recalls <code>INC-041</code> &amp;{" "}
                      <code>INC-053</code>, warning engineers away from restarts that previously caused outages.
                    </div>
                  </div>
                  <div className="curve-card" style={{ borderColor: "rgba(124, 58, 237, 0.35)" }}>
                    <span className="mode-tag memory">Interaction 20+ · Mastery</span>
                    <div style={{ fontWeight: 600 }}>Adapts to Team Preferences</div>
                    <div style={{ fontSize: 13, color: "var(--text-secondary)" }}>
                      Combines post-mortem guardrails, CI/CD deploy correlations, and user preferences (e.g., ArgoCD
                      vs. kubectl) into tailored first-try fixes.
                    </div>
                  </div>
                </div>

                <div className="ai-card">
                  <div className="plan-label">Live Bank Telemetry</div>
                  <div style={{ display: "flex", gap: 16, flexWrap: "wrap" }}>
                    <span className="chip">Bank: {health?.hindsight_bank_id || "sre-prod-team"}</span>
                    <span className="chip">Seeded Post-Mortems: {health?.seeded_count ?? 0}</span>
                    <span className="chip">Total Incidents: {health?.incident_count ?? 0}</span>
                    <span className="chip">Memory Events: {events.length}</span>
                  </div>
                </div>
              </div>
            )}
          </div>

          {/* Toggleable Right Memory Inspector Drawer */}
          {drawerOpen && activeView === "incident" && selectedIncident && (
            <aside className="drawer">
              <div className="drawer-head">
                <span>Hindsight Context</span>
                <button type="button" className="icon-btn" onClick={() => setDrawerOpen(false)}>
                  ✕
                </button>
              </div>
              <div className="drawer-body">
                {selectedIncident.reflection_text && (
                  <div className="memory-banner">
                    <div className="plan-label" style={{ marginBottom: 4 }}>
                      Synthesized Guidance
                    </div>
                    <div style={{ whiteSpace: "pre-wrap", fontSize: 12.5 }}>{selectedIncident.reflection_text}</div>
                  </div>
                )}
                {selectedIncident.recalled_memories.length > 0 ? (
                  selectedIncident.recalled_memories.map((m, idx) => (
                    <div key={idx} className="memory-item">
                      <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, color: "var(--violet)" }}>
                        <span>{m.memory_type}</span>
                        {m.occurred_at && <span>{formatRelative(m.occurred_at)}</span>}
                      </div>
                      <div>{m.text}</div>
                    </div>
                  ))
                ) : (
                  <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
                    Run <strong>Analyze with Hindsight</strong> to inspect recalled memories for this alert.
                  </div>
                )}
              </div>
            </aside>
          )}
        </div>
      </div>

      {/* Resolve & Teach Modal */}
      {resolveOpen && selectedIncident && (
        <div className="modal-backdrop" onClick={() => setResolveOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ margin: 0 }}>Resolve {selectedIncident.code} &amp; Retain Lesson</h3>
              <button type="button" className="icon-btn" onClick={() => setResolveOpen(false)}>
                ✕
              </button>
            </div>

            <form onSubmit={handleResolveSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div className="field">
                <label>What fix resolved the issue?</label>
                <textarea
                  rows={2}
                  value={workedFix}
                  onChange={(e) => setWorkedFix(e.target.value)}
                  placeholder="e.g., Set BATCH_SIZE=250 in search-indexer helm values; pod stabilized immediately."
                  required
                />
              </div>
              <div className="field">
                <label>What failed or made it worse?</label>
                <input
                  value={failedAttempts}
                  onChange={(e) => setFailedAttempts(e.target.value)}
                  placeholder="e.g., Restarting pods and increasing CPU did not help."
                />
              </div>
              <div className="field">
                <label>Operational guardrail for future incidents</label>
                <input
                  value={postmortemNote}
                  onChange={(e) => setPostmortemNote(e.target.value)}
                  placeholder="e.g., Always cap bulk re-index batch size at <= 250 docs."
                />
              </div>
              <div className="field">
                <label>Resolved by</label>
                <input value={resolvedBy} onChange={(e) => setResolvedBy(e.target.value)} />
              </div>

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button type="button" className="pill-btn" onClick={() => setResolveOpen(false)}>
                  Cancel
                </button>
                <button type="submit" className="pill-cta" disabled={busy !== null}>
                  {busy === "resolve" ? "Retaining..." : "Save & Teach Hindsight"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
