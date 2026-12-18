"use client";

import { FormEvent, useEffect, useState } from "react";
import { ArrowLeftRight, CheckCircle2, AlertTriangle, RefreshCw } from "lucide-react";
import {
  CrossVerificationItem,
  DocumentSummary,
  createCrossVerification,
  formatNullableCents,
  listCrossVerifications,
  listDocuments,
} from "@/lib/api";

export default function CrossVerifyPage() {
  const [docs, setDocs] = useState<DocumentSummary[]>([]);
  const [runs, setRuns] = useState<CrossVerificationItem[]>([]);
  const [sourceId, setSourceId] = useState<string>("");
  const [targetId, setTargetId] = useState<string>("");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    try {
      const [d, r] = await Promise.all([listDocuments(), listCrossVerifications()]);
      setDocs(d);
      setRuns(r);
      if (!sourceId && d[0]) setSourceId(String(d[0].id));
      if (!targetId && d[1]) setTargetId(String(d[1].id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load cross-verification data");
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleRun(e: FormEvent) {
    e.preventDefault();
    if (!sourceId || !targetId) return;
    setRunning(true);
    setError(null);
    try {
      await createCrossVerification(Number(sourceId), Number(targetId));
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cross-verification failed");
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            PDF-to-PDF &amp; PDF-to-Excel Cross-Verification
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Compare extracted PDF invoices against counterpart PDFs or uploaded Excel/CSV ledgers with deterministic cent-level variance checks.
          </p>
        </div>
        <button
          onClick={() => void refresh()}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          {error}
        </div>
      )}

      <form
        onSubmit={handleRun}
        className="grid gap-4 rounded-xl border border-slate-200 bg-white p-5 shadow-sm md:grid-cols-3"
      >
        <label className="block text-xs">
          <span className="font-semibold text-slate-700">Source Document (PDF / Image)</span>
          <select
            value={sourceId}
            onChange={(e) => setSourceId(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
          >
            <option value="">Select source...</option>
            {docs.map((d) => (
              <option key={d.id} value={d.id}>
                #{d.id} · {d.filename} ({d.file_kind}) — {d.invoice_number || "No Inv #"}
              </option>
            ))}
          </select>
        </label>

        <label className="block text-xs">
          <span className="font-semibold text-slate-700">Target Counterpart (PDF or Excel/CSV)</span>
          <select
            value={targetId}
            onChange={(e) => setTargetId(e.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
          >
            <option value="">Select target...</option>
            {docs.map((d) => (
              <option key={d.id} value={d.id}>
                #{d.id} · {d.filename} ({d.file_kind}) — {d.invoice_number || "Ledger"}
              </option>
            ))}
          </select>
        </label>

        <div className="flex items-end">
          <button
            type="submit"
            disabled={running || !sourceId || !targetId}
            className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
          >
            <ArrowLeftRight className="h-4 w-4" />
            {running ? "Verifying..." : "Run Cross-Verification"}
          </button>
        </div>
      </form>

      <div className="space-y-4">
        {runs.map((run) => (
          <div key={run.id} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2">
                {run.status === "matched" ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    matched
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
                    <AlertTriangle className="h-3.5 w-3.5" />
                    {run.status}
                  </span>
                )}
                <span className="font-mono text-xs text-slate-600">
                  {run.mode} · Doc #{run.source_document_id} vs Doc #{run.target_document_id}
                </span>
              </div>
              <div className="font-mono text-xs font-semibold text-slate-800">
                Discrepancies: {run.discrepancy_count} · Variance:{" "}
                {formatNullableCents(run.total_variance_cents)}
              </div>
            </div>

            {run.summary_json?.notes?.map((n, i) => (
              <p key={i} className="mt-2 text-xs text-slate-600">
                {n}
              </p>
            ))}

            {(run.summary_json?.field_diffs?.length ?? 0) > 0 && (
              <div className="mt-3 overflow-x-auto rounded-lg border border-slate-200">
                <table className="min-w-full divide-y divide-slate-200 text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 text-left">Field</th>
                      <th className="px-3 py-2 text-left">Source Value</th>
                      <th className="px-3 py-2 text-left">Target Value</th>
                      <th className="px-3 py-2 text-left">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {run.summary_json.field_diffs?.map((fd, idx) => (
                      <tr key={idx}>
                        <td className="px-3 py-1.5 font-mono font-semibold">{fd.field}</td>
                        <td className="px-3 py-1.5">{String(fd.source_value ?? "—")}</td>
                        <td className="px-3 py-1.5">{String(fd.target_value ?? "—")}</td>
                        <td className="px-3 py-1.5">
                          {fd.matched ? (
                            <span className="text-emerald-700">match</span>
                          ) : (
                            <span className="font-semibold text-rose-700">
                              mismatch ({fd.note})
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
