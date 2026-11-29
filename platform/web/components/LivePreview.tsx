"use client";
import { useEffect, useState } from "react";
import { api, type Preview } from "@/lib/api";

export default function LivePreview({ id }: { id: string }) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    async function refresh() {
      try { const p = await api.getPreview(id); if (active) { setPreview(p); setError(""); } }
      catch (e) { if (active) setError(e instanceof Error ? e.message : "Cannot check preview status."); }
    }
    void refresh();
    const timer = setInterval(refresh, 4000);
    return () => { active = false; clearInterval(timer); };
  }, [id]);
  async function change(start: boolean) {
    setBusy(true); setError("");
    try { setPreview(await (start ? api.startPreview(id) : api.stopPreview(id))); }
    catch (e) { setError(e instanceof Error ? e.message : "Preview request failed."); }
    finally { setBusy(false); }
  }
  const running = preview?.status === "running";
  const starting = preview?.status === "starting";
  return <section className="card">
    <h2>Live preview</h2>
    <p>Try this verified app in your browser. Preview data is temporary and is cleared when the preview stops. Download the ZIP to keep your own installation.</p>
    <p role="status">{busy ? "Updating preview..." : starting ? "Starting preview. The first build may take a few minutes..." : running ? `Ready - ${Math.ceil((preview.expires_in_seconds ?? 0) / 60)} minutes remaining` : preview?.status === "stopped" ? "Preview stopped or expired." : preview?.status === "failed" ? "Preview failed to start." : "Preview is not running."}</p>
    {running && preview.url && <a className="button" href={preview.url} target="_blank" rel="noopener noreferrer">Open preview</a>}
    {running ? <button className="secondary" disabled={busy} onClick={() => void change(false)}>Stop preview</button> : <button disabled={busy || starting} onClick={() => void change(true)}>{starting ? "Starting..." : "Start preview"}</button>}
    {(error || preview?.error) && <p className="error" role="alert">{error || preview?.error}</p>}
  </section>;
}
