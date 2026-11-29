"use client";

import { Fragment, useState } from "react";
import type { TraceEvent } from "@/lib/api";

const STAGE_LABEL: Record<string, string> = {
  queued: "Run",
  architect: "Architect",
  test_writer: "Test writer",
  db_builder: "Database",
  backend_builder: "Backend",
  frontend_builder: "Frontend",
  gate: "Verification gate",
  triage: "Failure triage",
  repair: "Repair",
  critic: "Tier 2 review",
  package: "Packaging",
  done: "Result",
};

interface Check {
  name: string;
  passed: boolean;
  detail?: string;
}

interface Finding {
  severity: string;
  file: string;
  rule: string | null;
  finding: string;
}

const CHECK_LABEL: Record<string, string> = {
  backend_build: "Backend builds",
  frontend_build: "Frontend type-checks and builds",
  migrate: "Database migrates and the backend starts",
  contract: "Contract conformance (routes and status codes)",
  api_tests: "API tests",
  ui_smoke: "Browser tests",
};

function Checks({ checks }: { checks: Check[] }) {
  return (
    <ul className="checks" aria-label="Gate checks">
      {checks.map((c) => (
        <li key={c.name} className={c.passed ? "ok" : "bad"}>
          <span aria-hidden="true">{c.passed ? "\u2713" : "\u2717"}</span>{" "}
          <span className="sr-only">{c.passed ? "passed:" : "failed:"}</span>
          {CHECK_LABEL[c.name] ?? c.name}
          {c.detail ? <span className="meta"> ({c.detail.slice(0, 160)})</span> : null}
        </li>
      ))}
    </ul>
  );
}

function Findings({ findings }: { findings: Finding[] }) {
  if (findings.length === 0) return <p className="meta">No concerns found.</p>;
  return (
    <ul className="findings">
      {findings.map((f, i) => (
        <li key={i}>
          <span className={`pill sev-${f.severity}`}>{f.severity}</span> <span className="mono">{f.file}</span>
          {f.rule ? <span className="meta"> {f.rule}</span> : null}: {f.finding}
        </li>
      ))}
    </ul>
  );
}

function Diffs({ diffs }: { diffs: Record<string, string> }) {
  return (
    <>
      {Object.entries(diffs).map(([path, diff]) => (
        <details key={path} open>
          <summary className="mono">diff {path}</summary>
          <pre className="mono">{diff}</pre>
        </details>
      ))}
    </>
  );
}

interface RepairInput {
  files: Record<string, string>;
  context_files: Record<string, string>;
  permitted_paths: string[];
  snapshot_hash: string;
  failure: { check: string; failing_tests: string[]; log_excerpt: string };
}

function RepairInspection({ request }: { request: RepairInput }) {
  return <section aria-label="Localizer inspection">
    <h3>Code selected for repair</h3>
    <p className="meta">These are suspected fault locations, not proof that every selected function is broken.
      This is the repair request captured before the repair call.</p>
    <p><strong>Failed check:</strong> {request.failure.check}</p>
    <ul>{request.failure.failing_tests.map(test => <li key={test} className="mono">{test}</li>)}</ul>
    <details open><summary>Failure evidence sent for repair</summary><pre>{request.failure.log_excerpt}</pre></details>
    {Object.entries(request.files).map(([path, code]) => <details open key={path}>
      <summary className="mono">Repair target: {path}</summary>
      <pre>{code.split("\n").map((line, index) => `${String(index + 1).padStart(4)} | ${line}`).join("\n")}</pre>
    </details>)}
    <p className="meta">Line numbers above are relative to each supplied snippet.</p>
    <details><summary>Allowed edit paths</summary><pre>{request.permitted_paths.join("\n")}</pre></details>
    <details><summary>Read-only context sent for repair</summary>
      {Object.entries(request.context_files).map(([path, code]) => <details key={path}>
        <summary className="mono">{path}</summary><pre>{code}</pre>
      </details>)}
    </details>
    <p className="meta mono">Failing build: {request.snapshot_hash}</p>
    <details><summary>Full repair request (JSON)</summary><pre>{JSON.stringify(request, null, 2)}</pre></details>
  </section>;
}

const AGENT_LABEL: Record<string, string> = {
  system: "SVAGA",
  architect: "Architect agent",
  test_writer: "Test writer agent",
  database_agent: "Database agent",
  backend_agent: "Backend agent",
  frontend_agent: "Frontend agent",
  verifier: "Verifier",
  repair_agent: "Repair model",
  fault_localizer: "Fault localizer",
  failure_judge: "Failure judge",
  triage: "Triage",
  packager: "Packager",
  critic: "Reviewer",
};

/** One block in the flow: consecutive events from the same stage and agent. */
interface Block {
  key: string;
  stage: string;
  agent: string;
  events: TraceEvent[];
}

function toBlocks(events: TraceEvent[]): Block[] {
  const blocks: Block[] = [];
  for (const e of events) {
    const last = blocks[blocks.length - 1];
    if (last && last.stage === e.stage && last.agent === e.agent) last.events.push(e);
    else blocks.push({ key: `${e.seq}`, stage: e.stage, agent: e.agent, events: [e] });
  }
  return blocks;
}

function colorOf(b: Block): string {
  if (b.agent === "repair_agent" || b.agent === "fault_localizer" || b.stage === "repair") return "repair";
  if (b.agent === "failure_judge" || b.stage === "triage") return "triage";
  if (b.stage === "done") {
    const s = b.events[b.events.length - 1].status;
    return s === "succeeded" ? "done-ok" : "done-bad";
  }
  return b.stage;
}

type BlockState = "running" | "ok" | "failed" | "done";

function stateOf(b: Block, isLast: boolean, finished: boolean): BlockState {
  const s = b.events[b.events.length - 1].status;
  if (s === "failed" || s === "blocked") return "failed";
  if (s === "succeeded") return "ok";
  return isLast && !finished ? "running" : "done";
}

const STATE_ICON: Record<BlockState, string> = { running: "", ok: "✓", failed: "✗", done: "•" };
const STATE_TEXT: Record<BlockState, string> = { running: "running", ok: "passed", failed: "failed", done: "done" };

function EventItem({ e }: { e: TraceEvent }) {
  const diffs = e.detail?.diffs as Record<string, string> | undefined;
  const checks = e.detail?.checks as Check[] | undefined;
  const findings = e.detail?.findings as Finding[] | undefined;
  const triageClass = e.stage === "triage" ? (e.detail?.class as string | undefined) : undefined;
  const repairInput = e.detail?.repair_request as RepairInput | undefined;
  const rest = { ...e.detail };
  delete rest.repair_request;
  delete rest.routing_reason;
  delete rest.diffs;
  delete rest.contract_sha256;
  delete rest.checks;
  delete rest.findings;
  return (
    <li className={`step st-${e.status}`}>
      <div className="step-head">
        <span className="stage">{STAGE_LABEL[e.stage] ?? e.stage}</span>
        <span className="agent">{e.agent}</span>
        <span className={`pill s-${e.status}`}>{e.status}</span>
        {e.attempt > 1 && <span className="meta">attempt {e.attempt}</span>}
        <span className="meta">{new Date(e.ts).toLocaleTimeString()}</span>
      </div>
      <div>{e.message}</div>
      {e.rationale && (
        <p className="why">
          <strong>Why: </strong>
          {e.rationale}
        </p>
      )}
      <div className="meta mono">
        {e.model && <>model {e.model} </>}
        {e.tokens ? <>· {e.tokens} tokens </> : null}
        {e.artifact_hash && <>· hash {e.artifact_hash.slice(0, 12)}</>}
      </div>
      {triageClass && (
        <p className="meta">
          Classified as <strong>{triageClass.replace("_", " ")}</strong>
          {triageClass === "app_defect" ? ": sent to repair." : ": not repairable, so the release stops here."}
        </p>
      )}
      {checks && checks.length > 0 && <Checks checks={checks} />}
      {findings && <Findings findings={findings} />}
      {typeof e.detail?.routing_reason === "string" && <p><strong>Model routing: </strong>{e.detail.routing_reason}</p>}
      {repairInput && <RepairInspection request={repairInput} />}
      {e.agent === "fault_localizer" && !repairInput && <p className="meta">This older run did not record the repair input in its progress events. New runs include the selected code.</p>}
      {diffs && <Diffs diffs={diffs} />}
      {Object.keys(rest).length > 0 && (
        <details>
          <summary className="meta">details</summary>
          <pre className="mono">{JSON.stringify(rest, null, 2)}</pre>
        </details>
      )}
    </li>
  );
}

export default function ThinkingPanel({ events, finished = false }: { events: TraceEvent[]; finished?: boolean }) {
  const [selected, setSelected] = useState<string | null>(null); // null: follow the newest block
  const blocks = toBlocks(events);
  const done = finished || blocks.some((b) => b.stage === "done");
  if (blocks.length === 0) {
    return (
      <div className="flow-box">
        <div className="flow" aria-label="Agent flow">
          <span className="flow-arrow moving" aria-hidden="true" />
          <span className="meta">Waiting for the first agent step...</span>
        </div>
      </div>
    );
  }
  const current = blocks.find((b) => b.key === selected) ?? blocks[blocks.length - 1];
  return (
    <div className="flow-box">
      <ol className="flow" aria-label="Agent flow">
        {blocks.map((b, i) => {
          const isLast = i === blocks.length - 1;
          const state = stateOf(b, isLast, done);
          const last = b.events[b.events.length - 1];
          const model = [...b.events].reverse().find((e) => e.model)?.model;
          const preGate = b.events.some((e) => e.detail?.pre_gate);
          return (
            <Fragment key={b.key}>
              <li className="flow-item">
                {i > 0 && <span className="flow-arrow" aria-hidden="true" />}
                <button type="button" className={`flow-block c-${colorOf(b)} b-${state}${b === current ? " selected" : ""}`}
                  aria-pressed={b === current} onClick={() => setSelected(b.key)}>
                  <span className="flow-top">
                    <span className="flow-title">{STAGE_LABEL[b.stage] ?? b.stage}</span>
                    <span className={`flow-state s-${state}`} aria-label={STATE_TEXT[state]}>
                      {state === "running" ? <span className="spinner" /> : STATE_ICON[state]}
                    </span>
                  </span>
                  <span className="flow-agent">{AGENT_LABEL[b.agent] ?? b.agent}{preGate ? " (pre-gate)" : ""}</span>
                  <span className="flow-msg">{last.message}</span>
                  <span className="flow-foot">
                    {model && <span className="flow-chip mono">{model}</span>}
                    <span className="flow-count">{b.events.length} step{b.events.length > 1 ? "s" : ""}</span>
                  </span>
                </button>
              </li>
            </Fragment>
          );
        })}
        {!done && <li className="flow-item"><span className="flow-arrow moving" role="img" aria-label="Working on the next step" /></li>}
      </ol>
      <div className="flow-detail">
        <div className="flow-detail-head">
          <h3>{STAGE_LABEL[current.stage] ?? current.stage} · {AGENT_LABEL[current.agent] ?? current.agent}</h3>
          {selected !== null && !done && (
            <button type="button" className="secondary" onClick={() => setSelected(null)}>Follow live</button>
          )}
        </div>
        <ol className="thinking" aria-label="Steps of the selected block">
          {current.events.map((e) => <EventItem key={e.seq} e={e} />)}
        </ol>
      </div>
      <details className="flow-all">
        <summary>Show every step ({events.length})</summary>
        <ol className="thinking" aria-label="Thinking panel">
          {events.map((e) => <EventItem key={e.seq} e={e} />)}
        </ol>
      </details>
    </div>
  );
}
