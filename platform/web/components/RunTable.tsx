"use client";

import Link from "next/link";
import type { Run } from "@/lib/api";

export function RunTable({ runs, onDelete }: { runs: Run[]; onDelete?: (id: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="runs">
        <thead>
          <tr>
            <th scope="col">Request</th>
            <th scope="col">Status</th>
            <th scope="col">Started</th>
            {onDelete && <th scope="col"><span className="sr-only">Actions</span></th>}
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => (
            <tr key={r.id}>
              <td>
                <Link href={`/runs/${r.id}`}>{r.request.slice(0, 90)}</Link>
              </td>
              <td>
                <span className={`pill s-${r.status}`}>{r.status.replace("_", " ")}</span>
              </td>
              <td className="meta">{new Date(r.created_at).toLocaleString()}</td>
              {onDelete && (
                <td>
                  {["queued", "running"].includes(r.status) ? null : (
                    <button type="button" className="secondary" onClick={() => onDelete(r.id)}
                            aria-label={`Delete run: ${r.request.slice(0, 40)}`}>
                      Delete
                    </button>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
