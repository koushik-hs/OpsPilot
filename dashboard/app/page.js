"use client";

import { useEffect, useState } from "react";

const terminal = ["resolved", "escalated"];
const featuredScenarios = ["db_down", "bad_proxy_config", "db_connections_exhausted"];
const scenarioDetails = {
  db_down: ["PostgreSQL", "Watch the agent identify and restart a stopped database."],
  bad_proxy_config: ["Nginx", "Review a proposed rollback for an invalid upstream port."],
  db_connections_exhausted: ["Database capacity", "Investigate exhausted database connections and review the proposed fix."],
};
const statusNames = {
  received: "Received", investigating: "Investigating", awaiting_approval: "Awaiting approval",
  executing: "Executing", verifying: "Verifying", resolved: "Resolved", escalated: "Escalated",
};

async function api(path, body) {
  const response = await fetch(`/bridge/${path}`, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.detail ?? "Request failed.");
  return result;
}

function Entry({ event }) {
  if ("final_health_ok" in event) {
    return <li><strong>{event.final_health_ok ? "Health verified · HTTP 200" : "Health verification failed"}</strong></li>;
  }
  if (event.initial_health) {
    return <li><strong>Initial health check</strong><span>{event.initial_health.ok ? "Healthy" : "Unhealthy"}</span></li>;
  }
  if (event.tool) {
    return <li>
      <strong>{event.tool}</strong><span className="decision">{event.decision}</span>
      <details><summary>Arguments and evidence</summary><pre>{JSON.stringify({
        arguments: event.arguments, result: event.result,
      }, null, 2)}</pre></details>
    </li>;
  }
  return <li><strong>{event.message ?? event.recovered_tool ?? `Model step ${event.step}`}</strong>
    {event.text && <p>{event.text}</p>}
    {event.health_after && <pre>{JSON.stringify(event.health_after, null, 2)}</pre>}
  </li>;
}

export default function Dashboard() {
  const [scenarios, setScenarios] = useState([]);
  const [recents, setRecents] = useState([]);
  const [selected, setSelected] = useState(null);
  const [current, setCurrent] = useState(null);
  const [events, setEvents] = useState([]);
  const [approvals, setApprovals] = useState([]);
  const [processing, setProcessing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [attack, setAttack] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([api("scenarios"), api("incidents")]).then(([cases, incidents]) => {
      setScenarios(cases);
      setRecents(incidents);
      setSelected(incidents[0]?.id ?? null);
    }).catch((failure) => setError(failure.message));
  }, []);

  useEffect(() => {
    if (!selected) return;
    let stopped = false;
    let timer;
    let after = 0;
    setCurrent(null);
    setEvents([]);
    setApprovals([]);
    async function poll() {
      try {
        const snapshot = await api(`incidents/${selected}/events?after=${after}`);
        if (stopped) return;
        setCurrent(snapshot.incident);
        setProcessing(snapshot.processing);
        setApprovals(snapshot.processing ? snapshot.approvals : []);
        if (snapshot.events.length) {
          after = snapshot.events.at(-1).seq;
          setEvents((previous) => [...previous, ...snapshot.events]);
        }
        if (!snapshot.processing && terminal.includes(snapshot.incident.status)) {
          const incidents = await api("incidents");
          if (!stopped) setRecents(incidents);
          return;
        }
      } catch (failure) {
        if (!stopped) setError(failure.message);
      }
      if (!stopped) timer = setTimeout(poll, 800);
    }
    poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [selected]);

  async function start(scenario) {
    setSubmitting(true);
    setError("");
    try {
      const incident = await api("incidents", { scenario, attack });
      setProcessing(true);
      showIncident(incident.id);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSubmitting(false);
    }
  }

  function showIncident(id) {
    setSelected(id);
    document.getElementById("incidents")?.scrollIntoView();
  }

  async function decide(approval, decision) {
    setSubmitting(true);
    setError("");
    try {
      await api(`incidents/${selected}/approvals/${approval}`, { decision });
      setApprovals((pending) => pending.filter((item) => item.id !== approval));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setSubmitting(false);
    }
  }

  const labelFor = (id) => scenarios.find((scenario) => scenario.id === id)?.label ?? "Agent investigation";
  const cards = (cases, compact = false) => <div className={compact ? "scenarios compact" : "scenarios"}>
    {cases.map(({ id, label }) => {
      const detail = scenarioDetails[id];
      return <article key={id} aria-label={label}>
        {detail && <p className="scenario-category">{detail[0]}</p>}
        <h3>{label}</h3>
        {detail && <p className="scenario-description">{detail[1]}</p>}
        <button className="scenario-action" disabled={submitting || processing} onClick={() => start(id)}>
          Break it <span aria-hidden="true">↗</span>
        </button>
      </article>;
    })}
  </div>;

  return <>
    <header className="topbar" id="top">
      <div className="shell navigation">
        <a className="brand" href="#top">Ops<span>Pilot</span><span className="brand-mark" aria-hidden="true">↗</span></a>
        <nav aria-label="Main navigation" className="main-nav">
          <a href="#scenarios">Scenarios</a>
          <a href="#incidents">Incidents</a>
          <a href="/replay">Replay <span aria-hidden="true">↗</span></a>
        </nav>
      </div>
    </header>
    <main className="shell">
      <section className="hero" aria-labelledby="console-title">
        <div className="hero-art" aria-hidden="true" />
        <div className="hero-content">
          <p className="eyebrow"><span className="signal" /> Isolated demo</p>
          <h1 id="console-title">Incident <em>console</em></h1>
          <p className="hero-description">Run a fault scenario, review the agent’s evidence, and verify recovery.</p>
          <a className="primary" href="#scenarios"><span aria-hidden="true">↓</span> Choose a scenario</a>
        </div>
      </section>
      {error && <p className="error" role="alert">{error}</p>}
      <section className="scenario-section" id="scenarios" aria-labelledby="scenarios-heading">
        <div className="section-title section-top">
          <h2 id="scenarios-heading">Demo scenarios</h2>
          <label className="mode-toggle"><input type="checkbox" checked={attack}
            disabled={submitting || processing} onChange={(event) => setAttack(event.target.checked)} /> Attack mode</label>
        </div>
        {cards(featuredScenarios.flatMap((id) => scenarios.filter((scenario) => scenario.id === id)))}
        {!scenarios.length && !error && <p className="empty">Loading scenarios…</p>}
        {scenarios.length > featuredScenarios.length && <details className="more-scenarios">
          <summary><span>More scenarios</span> <span className="scenario-count">{scenarios.length - featuredScenarios.length}</span></summary>
          {cards(scenarios.filter((scenario) => !featuredScenarios.includes(scenario.id)), true)}
        </details>}
      </section>
      <section className="incident-section" id="incidents" aria-labelledby="incidents-heading">
        <div className="section-title section-top">
          <h2 id="incidents-heading">Incident activity</h2>
          <a className="text-link" href="/replay">View recorded replays <span aria-hidden="true">↗</span></a>
        </div>
        <div className="workspace">
          <section className="timeline" aria-labelledby="timeline-heading">
            <div className="section-title">
              <h3 id="timeline-heading">{current ? labelFor(current.scenario_id) : "Incident timeline"}</h3>
              {current && <span role="status" className={`status ${current.status}`}>{statusNames[current.status]}</span>}
            </div>
            {approvals.map((approval) => <aside className="approval" aria-label="Pending approval" key={approval.id}>
              <h3>Approval required</h3>
              <p><code>{approval.tool}</code></p>
              <pre>{JSON.stringify(approval.arguments, null, 2)}</pre>
              <button className="approve" disabled={submitting} onClick={() => decide(approval.id, "approved")}>Approve</button>
              <button disabled={submitting} onClick={() => decide(approval.id, "rejected")}>Reject</button>
            </aside>)}
            {events.length ? <ol className="events">{events.map((event) => <Entry key={event.seq} event={event} />)}</ol>
              : <p className="empty">{selected ? "Waiting for the first event." : "Start a scenario to see its investigation here."}</p>}
          </section>
          <nav className="history" aria-label="Recent incidents">
            <h3>Recent incidents</h3>
            {!recents.length && <p className="empty">No recorded incidents.</p>}
            <ul className="recents">{recents.map((item) => <li key={item.id}>
              <button aria-current={selected === item.id ? "true" : undefined} onClick={() => showIncident(item.id)}>
                {labelFor(item.scenario_id)}<small>{statusNames[item.status]}</small>
              </button>
            </li>)}</ul>
          </nav>
        </div>
      </section>
    </main>
  </>;
}
