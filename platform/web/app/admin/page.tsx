"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/Session";
import { api, type AdminModels, type AdminUsage } from "@/lib/api";

function Table({ caption, head, rows }: { caption: string; head: string[]; rows: (string | number | null)[][] }) {
  return (
    <div className="table-wrap">
      <table className="runs">
        <caption>{caption}</caption>
        <thead>
          <tr>
            {head.map((h) => (
              <th scope="col" key={h}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={head.length} className="meta">
                No data yet.
              </td>
            </tr>
          ) : (
            rows.map((r, i) => (
              <tr key={i}>
                {r.map((c, j) => (
                  <td key={j}>{c ?? "-"}</td>
                ))}
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}

const pct = (a: number, b: number) => (b ? `${Math.round((100 * a) / b)}%` : "-");

export default function Admin() {
  const { user } = useSession();
  const [usage, setUsage] = useState<AdminUsage | null>(null);
  const [models, setModels] = useState<AdminModels | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (user?.role !== "admin") return;
    Promise.all([api.adminUsage(), api.adminModels()])
      .then(([u, m]) => {
        setUsage(u);
        setModels(m);
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, [user]);

  if (!user) return null;
  if (user.role !== "admin") return <section className="card"><h1>Admins only</h1></section>;
  const t = usage?.totals ?? {};
  return (
    <div className="layout">
      <section className="card">
        <h1>Usage</h1>
        <p className="meta">Counts and timings only. Admins cannot read other users' requests, traces or bundles.</p>
        {error && <p className="error" role="alert">{error}</p>}
        <dl className="stats">
          {(["runs", "succeeded", "blocked", "failed", "stopped", "active", "mean_seconds", "mean_repair_rounds"] as const).map((k) => (
            <div key={k}>
              <dt>{k.replace(/_/g, " ")}</dt>
              <dd>{t[k] ?? "-"}</dd>
            </div>
          ))}
        </dl>
        {usage && (
          <>
            <Table caption="Users" head={["Email", "Role", "Runs", "Passed", "Last run"]}
                   rows={usage.users.map((u) => [u.email, u.role, u.runs, u.succeeded,
                                                 u.last_run ? new Date(u.last_run).toLocaleString() : null])} />
            <Table caption="Last 30 days" head={["Day", "Runs", "Passed"]}
                   rows={usage.daily.map((d) => [d.day, d.runs, d.succeeded])} />
          </>
        )}
      </section>
      {models && (
        <section className="card">
          <h1>Model and gate metrics</h1>
          <Table caption="Agents" head={["Agent", "Model", "Calls", "Failed", "Tokens"]}
                 rows={models.agents.map((a) => [a.agent, a.model, a.calls, a.failed, a.tokens])} />
          <Table caption="Gate checks" head={["Check", "Runs", "Passed", "Pass rate"]}
                 rows={models.gate_checks.map((c) => [c.check, c.runs, c.passed, pct(c.passed, c.runs)])} />
          <Table caption="Failure triage" head={["Class", "Count"]} rows={models.triage.map((x) => [x.class, x.n])} />
          <Table caption="Repairs" head={["Outcome", "Model", "Count"]} rows={models.repairs.map((x) => [x.status, x.model, x.n])} />
        </section>
      )}
    </div>
  );
}
