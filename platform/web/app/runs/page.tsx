"use client";

import { useEffect, useState } from "react";
import { RunTable } from "@/components/RunTable";
import { useSession } from "@/components/Session";
import { api, type Run } from "@/lib/api";

export default function History() {
  const { user } = useSession();
  const [runs, setRuns] = useState<Run[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!user) return;
    let active = true;
    async function refresh() {
      try {
        const result = await api.listRuns();
        if (active) { setRuns(result); setError(""); }
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : "Could not load runs.");
      } finally { if (active) setLoading(false); }
    }
    void refresh();
    const timer = setInterval(refresh, 5000);
    return () => { active = false; clearInterval(timer); };
  }, [user]);
  if (!user) return null;
  return <section className="card">
    <h1>Run history</h1>
    <p role="alert" className="error">{error}</p>
    {loading ? <p>Loading runs...</p> : runs.length ? <RunTable runs={runs} /> : <p>No runs yet.</p>}
  </section>;
}
