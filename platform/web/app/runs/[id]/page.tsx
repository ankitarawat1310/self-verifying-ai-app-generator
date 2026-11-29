"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import LivePreview from "@/components/LivePreview";
import ThinkingPanel from "@/components/ThinkingPanel";
import { useSession } from "@/components/Session";
import { api, FINISHED, type Run, type TraceEvent } from "@/lib/api";

export default function RunDetails() {
  const { id } = useParams<{ id: string }>();
  const { user } = useSession();
  const [run, setRun] = useState<Run | null>(null);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [error, setError] = useState("");
  const [connection, setConnection] = useState("Connecting to progress...");
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    if (!user) return;
    let active = true;
    let stream: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let poll: ReturnType<typeof setInterval> | undefined;
    let last = -1;
    setRun(null); setEvents([]); setError("");
    async function refresh() {
      try {
        const result = await api.getRun(id);
        if (!active) return;
        setRun(result); setError("");
        if (FINISHED.has(result.status) && poll) clearInterval(poll);
      } catch (e) {
        if (active) setError(e instanceof Error ? e.message : "Could not load run.");
      }
    }
    function connect() {
      if (!active) return;
      stream = new EventSource(api.eventsUrl(id, last), { withCredentials: true });
      stream.onopen = () => { if (active) setConnection("Receiving progress"); };
      stream.addEventListener("trace", (message) => {
        if (!active) return;
        try {
          const event = JSON.parse((message as MessageEvent).data) as TraceEvent;
          if (event.seq <= last) return;
          last = event.seq;
          setEvents((previous) => [...previous, event]);
        } catch { setConnection("Could not read a progress event."); }
      });
      stream.addEventListener("end", () => {
        stream?.close();
        if (active) { setConnection("Progress complete"); void refresh(); }
      });
      stream.onerror = () => {
        stream?.close();
        if (active) {
          setConnection("Connection interrupted. Reconnecting...");
          retry = setTimeout(connect, 3000);
        }
      };
    }
    poll = setInterval(refresh, 3000);
    void api.getRun(id).then((result) => {
      if (!active) return;
      setRun(result);
      if (FINISHED.has(result.status)) clearInterval(poll);
      connect();
    }).catch((e) => {
      if (active) { setError(e instanceof Error ? e.message : "Could not load run."); clearInterval(poll); }
    });
    return () => { active = false; stream?.close(); clearTimeout(retry); clearInterval(poll); };
  }, [id, user]);

  async function cancel() {
    setCancelling(true);
    try { setRun(await api.cancelRun(id)); }
    catch (e) { setError(e instanceof Error ? e.message : "Could not cancel run."); }
    finally { setCancelling(false); }
  }

  if (!user) return null;
  return <>
    <section className="card">
      <Link href="/runs">Back to history</Link>
      <h1>Run details</h1>
      <p role="alert" className="error">{error}</p>
      {!run && !error && <p>Loading run...</p>}
      {run && <>
        <p>{run.request}</p>
        <p className="meta">Generation model: {run.generation_model ?? "Not recorded for this older run"}</p>
        <p className="meta">Python repair model: {run.repair_model ?? "Not recorded for this older run"}</p>
        <p className="meta">Fallback repair model: {run.fallback_model ?? "Not recorded for this older run"}</p>
        <div className="verdict" aria-live="polite">
          <span className={`pill s-${run.status}`}>{run.status.replaceAll("_", " ")}</span>
          <span className="meta">Repair rounds: {run.repair_rounds ?? 0}</span>
          {!FINISHED.has(run.status) && <button className="secondary" onClick={cancel}
            disabled={cancelling || run.cancel_requested}>
            {run.cancel_requested ? "Cancellation requested" : cancelling ? "Cancelling..." : "Cancel run"}
          </button>}
          {run.status === "succeeded" && run.has_bundle &&
            <a className="button" href={api.bundleUrl(id)}>Download app ZIP</a>}
        </div>
        {run.error && <p className="error" role="alert">{run.error}</p>}
        <p className="meta mono">Run ID: {run.id}</p>
      </>}
    </section>
    {run?.status === "succeeded" && run.has_bundle && <LivePreview id={id} />}
    {run && <section className="card">
      <h2>Thinking panel</h2>
      <p className="meta" role="status">{connection}</p>
      <ThinkingPanel events={events} finished={FINISHED.has(run.status)} />
    </section>}
  </>;
}
