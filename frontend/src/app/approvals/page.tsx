"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Clock,
  ExternalLink,
  RefreshCw,
} from "lucide-react";
import {
  PendingApprovalItem,
  decideApproval,
  formatCents,
  getInvoicePdfUrl,
  listPendingApprovals,
} from "@/lib/api";

export default function ApprovalsInboxPage() {
  const [items, setItems] = useState<PendingApprovalItem[]>([]);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{
    kind: "success" | "error";
    text: string;
  } | null>(null);

  async function refresh() {
    setLoading(true);
    try {
      const data = await listPendingApprovals();
      setItems(data);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to load pending approvals",
      });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function handleDecision(
    flowId: string,
    decision: "approved" | "disputed" | "rejected"
  ) {
    setSubmittingId(flowId);
    setBanner(null);
    try {
      const note = notes[flowId] || `Controller selected ${decision}`;
      const updated = await decideApproval(flowId, decision, note);
      setBanner({
        kind: "success",
        text: `Flow resumed & completed for ${updated.invoice_number} → final status: ${updated.status.toUpperCase()}`,
      });
      await refresh();
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to resume flow",
      });
    } finally {
      setSubmittingId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Controller Approval Inbox (Async HITL Queue)
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Paused CrewAI Flow executions persisted in Neon{" "}
            <code className="rounded bg-slate-200 px-1 py-0.5 font-mono text-xs">
              pending_feedback
            </code>
            . Submitting a decision calls{" "}
            <code className="rounded bg-slate-200 px-1 py-0.5 font-mono text-xs">
              Flow.from_pending(...).resume_async()
            </code>
            .
          </p>
        </div>

        <button
          onClick={() => void refresh()}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 shadow-sm hover:bg-slate-50"
        >
          <RefreshCw className="h-4 w-4" />
          Refresh Queue
        </button>
      </div>

      {banner && (
        <div
          className={`rounded-lg border px-4 py-3 text-sm ${
            banner.kind === "success"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-rose-200 bg-rose-50 text-rose-800"
          }`}
        >
          {banner.text}
        </div>
      )}

      {loading ? (
        <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">
          Loading pending approvals from Neon...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center">
          <Clock className="mx-auto h-8 w-8 text-slate-400" />
          <h2 className="mt-3 text-base font-semibold text-slate-900">
            No Pending Controller Approvals
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            All escalated invoices have been resolved, or upload a non-compliant invoice on the dashboard to trigger an async HITL checkpoint.
          </p>
          <Link
            href="/"
            className="mt-4 inline-flex items-center rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Go to Dashboard &amp; Upload
          </Link>
        </div>
      ) : (
        <div className="space-y-5">
          {items.map((item) => {
            const busy = submittingId === item.flow_id;
            return (
              <div
                key={item.flow_id}
                className="overflow-hidden rounded-xl border border-amber-200 bg-white shadow-sm"
              >
                <div className="flex flex-wrap items-center justify-between gap-4 border-b border-amber-100 bg-amber-50/70 px-6 py-4">
                  <div>
                    <div className="flex items-center gap-2.5">
                      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
                        <Clock className="h-3.5 w-3.5" />
                        AWAITING CONTROLLER
                      </span>
                      <span className="font-mono text-sm font-bold text-slate-900">
                        {item.invoice_number}
                      </span>
                      <span className="font-mono text-xs text-slate-500">
                        {item.vendor_code} · {item.po_number}
                      </span>
                    </div>
                    <p className="mt-1 font-mono text-xs text-slate-500">
                      Flow ID: {item.flow_id} · Method: {item.method_name}
                    </p>
                  </div>

                  <div className="flex items-center gap-6">
                    <div className="text-right">
                      <div className="text-xs text-slate-500">Invoice Total</div>
                      <div className="font-mono text-base font-bold tabular-nums text-slate-900">
                        {formatCents(item.total_cents)}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-xs text-rose-600">Detected Leakage</div>
                      <div className="font-mono text-base font-bold tabular-nums text-rose-700">
                        {formatCents(item.leakage_cents)}
                      </div>
                    </div>
                    {item.invoice_id && (
                      <a
                        href={getInvoicePdfUrl(item.invoice_id)}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                      >
                        View PDF <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    )}
                  </div>
                </div>

                <div className="space-y-4 p-6">
                  {item.executive_summary && (
                    <div className="rounded-lg bg-slate-50 p-3.5 text-sm text-slate-800">
                      <span className="font-semibold text-slate-900">
                        Controller Brief:{" "}
                      </span>
                      {item.executive_summary}
                    </div>
                  )}

                  {item.findings.length > 0 && (
                    <div className="space-y-2">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                        Compliance Findings &amp; Cited Clauses
                      </h3>
                      <div className="grid gap-2 sm:grid-cols-2">
                        {item.findings.map((f, idx) => (
                          <div
                            key={`${item.flow_id}-finding-${idx}`}
                            className="rounded-lg border border-slate-200 bg-white p-3 text-xs"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-mono font-semibold text-slate-900">
                                {f.finding_type}
                              </span>
                              <span className="font-mono font-bold tabular-nums text-rose-700">
                                {formatCents(f.amount_impact_cents)}
                              </span>
                            </div>
                            <div className="mt-1 font-medium text-blue-700">
                              {f.clause_citation}
                            </div>
                            <p className="mt-1 text-slate-600">{f.explanation}</p>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  <div className="flex flex-col gap-3 border-t border-slate-100 pt-4 sm:flex-row sm:items-center sm:justify-between">
                    <input
                      type="text"
                      value={notes[item.flow_id] ?? ""}
                      onChange={(e) =>
                        setNotes((prev) => ({
                          ...prev,
                          [item.flow_id]: e.target.value,
                        }))
                      }
                      placeholder="Controller rationale / credit memo instructions (logged with SHA-256)..."
                      className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none sm:max-w-md"
                    />

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        disabled={busy}
                        onClick={() => void handleDecision(item.flow_id, "approved")}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-emerald-700 disabled:opacity-50"
                      >
                        <CheckCircle2 className="h-4 w-4" />
                        Approve Override
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => void handleDecision(item.flow_id, "disputed")}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-amber-700 disabled:opacity-50"
                      >
                        <AlertTriangle className="h-4 w-4" />
                        Dispute Leakage
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => void handleDecision(item.flow_id, "rejected")}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3.5 py-2 text-sm font-medium text-white shadow-sm hover:bg-rose-700 disabled:opacity-50"
                      >
                        <XCircle className="h-4 w-4" />
                        Reject Invoice
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
