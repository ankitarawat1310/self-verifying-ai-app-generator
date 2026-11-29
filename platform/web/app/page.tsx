"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { RunTable } from "@/components/RunTable";
import { useSession } from "@/components/Session";
import { api, ApiError, type Run } from "@/lib/api";

const EXAMPLE = "Inventory tracker: items with name and quantity; list, add, edit, delete";

export default function Home() {
  const router = useRouter();
  const { user } = useSession();
  const [models, setModels] = useState<string[]>([]);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [repairModels, setRepairModels] = useState<string[]>([]);
  const [repairModel, setRepairModel] = useState("");
  const [fallbackModel, setFallbackModel] = useState("");
  const [model, setModel] = useState("");
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelError, setModelError] = useState("");
  const [request, setRequest] = useState(EXAMPLE);
  const [plantBug, setPlantBug] = useState(false);
  const [critic, setCritic] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);

  useEffect(() => {
    if (user) api.listRuns(5).then(setRuns).catch(() => setError("Cannot reach the platform API. Is it running?"));
  }, [user]);

  useEffect(() => {
    if (!user) return;
    setModelsLoading(true);
    api.listModels().then((catalog) => {
      setModels(catalog.models);
      setLabels(catalog.labels ?? {});
      setRepairModels(catalog.repair_models);
      setRepairModel(catalog.repair_models.includes(catalog.repair_default) ? catalog.repair_default : "");
      setModelError([catalog.generation_error, catalog.repair_error].filter(Boolean).join(" "));
      setModel(catalog.models.includes(catalog.default) ? catalog.default : catalog.models.find(m => m === catalog.default + ":latest") ?? "");
    }).catch((e) => setModelError(e instanceof ApiError && e.status === 503 ? e.message : "Cannot load models. Check the model server and refresh.")).finally(() => setModelsLoading(false));
  }, [user]);

  async function onSubmit(ev: FormEvent) {
    ev.preventDefault();
    setError("");
    if (request.trim().length < 10) {
      setError("Describe the app in at least 10 characters.");
      return;
    }
    setBusy(true);
    try {
      const run = await api.createRun(request.trim(), plantBug, critic, model, repairModel, fallbackModel);  // empty: the server picks (the builder model for hybrid)
      router.push(`/runs/${run.id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start the run.");
      setBusy(false);
    }
  }

  if (!user) return null;
  return (
    <div className="layout">
      <section className="card">
        <h1>Describe the app you need</h1>
        <form onSubmit={onSubmit}>
          <label htmlFor="generation-model">App generation model</label>
          <select id="generation-model" disabled={modelsLoading} value={model} onChange={e => setModel(e.target.value)} required>
            <option value="" disabled>{modelsLoading ? "Loading generation models…" : "Select a model"}</option>
            {models.map(name => <option key={name} value={name}>{labels[name] ?? name}</option>)}
          </select>
          <label htmlFor="repair-model">Python repair model (fine-tuned)</label>
          <select id="repair-model" disabled={modelsLoading} value={repairModel} onChange={e => setRepairModel(e.target.value)} required>
            <option value="" disabled>{modelsLoading ? "Loading repair models…" : "Select a repair model"}</option>
            {repairModels.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
          <p className="meta">Enabled models for localized Python repairs. Additional fine-tuned models appear after deployment and configuration.</p>
          <details><summary>Advanced repair settings</summary>
            <label htmlFor="fallback-model">Fallback repair model</label>
            <select id="fallback-model" value={fallbackModel} onChange={e => setFallbackModel(e.target.value)}>
              <option value="">{model.startsWith("hybrid:") ? "Same as the hybrid builder model" : "Same as generation model"}</option>
              {models.filter(name => !name.startsWith("hybrid:")).map(name => <option key={name} value={name}>{name}</option>)}
            </select>
            <p className="meta">Used for TypeScript and whole-file repairs.</p>
          </details>
          <p role="alert" className="error">{modelError}</p>
          <label htmlFor="request" className="sr-only">
            App request
          </label>
          <textarea id="request" value={request} maxLength={2000} onChange={(e) => setRequest(e.target.value)} />
          <p className="meta">{request.length} / 2000 characters</p>
          <label className="check">
            <input type="checkbox" checked={critic} onChange={(e) => setCritic(e.target.checked)} />
            Tier 2 review: an LLM reads the passing code and lists concerns (advice only, never blocks)
          </label>
          <label className="check">
            <input type="checkbox" checked={plantBug} onChange={(e) => setPlantBug(e.target.checked)} />
            Demo: plant a bug so the repair loop runs
          </label>
          <button type="submit" disabled={busy || !model || !repairModel}>
            {busy ? "Starting..." : "Generate and verify"}
          </button>
          <div role="alert" aria-live="assertive" className="error">
            {error}
          </div>
        </form>
        <h2>What SVAGA builds</h2>
        <p className="meta">
          Small data apps on one stack: React frontend, FastAPI backend, Postgres database, packaged with docker-compose.
          Every app is built, migrated and tested in a sandbox; only an app that passes its checks is packaged. Payments,
          third-party APIs, real-time features, file uploads and mobile apps are out of scope.
        </p>
      </section>

      <section className="card">
        <h2>
          Recent runs <Link href="/runs" className="meta">see all</Link>
        </h2>
        {runs.length === 0 ? <p className="meta">No runs yet.</p> : <RunTable runs={runs} />}
      </section>
    </div>
  );
}
