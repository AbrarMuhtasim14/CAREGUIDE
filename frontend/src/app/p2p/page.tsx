"use client";

import { useEffect, useState, FormEvent } from "react";
import Link from "next/link";
import {
  Upload,
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Play,
  ExternalLink,
  RefreshCw,
  ShieldAlert,
  DollarSign,
  FileSearch,
} from "lucide-react";
import {
  InvoiceDetail,
  InvoiceSummary,
  SampleInvoiceMeta,
  formatCents,
  getInvoice,
  getInvoicePdfUrl,
  listInvoices,
  listPendingApprovals,
  listSampleInvoices,
  runSampleInvoice,
  uploadInvoicePdf,
} from "@/lib/api";

function StatusBadge({ status }: { status: string }) {
  const s = status.toLowerCase();
  if (s === "auto_approved" || s === "approved") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
        <CheckCircle2 className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  if (s === "awaiting_controller" || s === "disputed") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
        <AlertTriangle className="h-3.5 w-3.5" />
        {status}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-rose-100 px-2.5 py-0.5 text-xs font-semibold text-rose-800">
      <XCircle className="h-3.5 w-3.5" />
      {status}
    </span>
  );
}

function ExtractionModeBadge({ mode }: { mode?: string }) {
  const m = (mode || "").toLowerCase();
  if (!m) return null;
  const labels: Record<string, { text: string; cls: string }> = {
    vision_scanned_pdf: {
      text: "SubQ Vision (Scanned PDF)",
      cls: "bg-indigo-100 text-indigo-800",
    },
    vision_image_receipt: {
      text: "SubQ Vision (Image Receipt)",
      cls: "bg-indigo-100 text-indigo-800",
    },
    vision_layout_recovery: {
      text: "SubQ Vision (Layout Recovery)",
      cls: "bg-purple-100 text-purple-800",
    },
    digital_text: {
      text: "SubQ Text Structured",
      cls: "bg-slate-100 text-slate-700",
    },
    offline_fallback: {
      text: "Offline Deterministic",
      cls: "bg-slate-100 text-slate-600",
    },
  };
  const cfg = labels[m] || { text: mode || "", cls: "bg-slate-100 text-slate-700" };
  return (
    <span className={`rounded-full px-2 py-0.5 font-mono text-[11px] font-medium ${cfg.cls}`}>
      {cfg.text}
    </span>
  );
}

export default function DashboardPage() {
  const [invoices, setInvoices] = useState<InvoiceSummary[]>([]);
  const [samples, setSamples] = useState<SampleInvoiceMeta[]>([]);
  const [pendingCount, setPendingCount] = useState(0);
  const [selectedDetail, setSelectedDetail] = useState<InvoiceDetail | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState<{
    kind: "success" | "error";
    text: string;
  } | null>(null);

  async function refreshAll(selectId?: number) {
    setLoading(true);
    try {
      const [invList, sampleList, pending] = await Promise.all([
        listInvoices(),
        listSampleInvoices(),
        listPendingApprovals(),
      ]);
      setInvoices(invList);
      setSamples(sampleList);
      setPendingCount(pending.length);
      const targetId = selectId ?? invList[0]?.id;
      if (targetId) {
        const detail = await getInvoice(targetId);
        setSelectedDetail(detail);
      } else {
        setSelectedDetail(null);
      }
    } catch (err) {
      setMessage({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to load dashboard data",
      });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refreshAll();
  }, []);

  async function handleUpload(e: FormEvent) {
    e.preventDefault();
    if (!selectedFile) return;
    setBusy(true);
    setMessage(null);
    try {
      const detail = await uploadInvoicePdf(selectedFile);
      setSelectedFile(null);
      setSelectedDetail(detail);
      setMessage({
        kind: "success",
        text: `Processed ${detail.invoice_number} (${detail.status}) — Leakage detected: ${formatCents(detail.leakage_cents)}`,
      });
      await refreshAll(detail.id);
    } catch (err) {
      setMessage({
        kind: "error",
        text: err instanceof Error ? err.message : "Upload processing failed",
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleRunSample(filename: string) {
    setBusy(true);
    setMessage(null);
    try {
      const detail = await runSampleInvoice(filename);
      setSelectedDetail(detail);
      setMessage({
        kind: "success",
        text: `Executed Flow for ${detail.invoice_number} → ${detail.status}`,
      });
      await refreshAll(detail.id);
    } catch (err) {
      setMessage({
        kind: "error",
        text: err instanceof Error ? err.message : "Sample execution failed",
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleSelectInvoice(invoiceId: number) {
    try {
      const detail = await getInvoice(invoiceId);
      setSelectedDetail(detail);
    } catch (err) {
      setMessage({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to fetch invoice",
      });
    }
  }

  const totalExposureCents = invoices.reduce(
    (acc, inv) => acc + (inv.leakage_cents || 0),
    0
  );
  const autoApprovedCount = invoices.filter((i) =>
    ["auto_approved", "approved"].includes(i.status)
  ).length;
  const blockedCount = invoices.filter((i) => i.status === "rejected").length;

  return (
    <div className="space-y-6">
      {/* KPI Strip */}
      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="text-xs font-medium uppercase tracking-wider text-slate-500">
            Processed Invoices
          </div>
          <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-slate-900">
            {invoices.length}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Persisted in Neon Postgres
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-amber-700">
            <span>Awaiting Controller</span>
            <AlertTriangle className="h-4 w-4 text-amber-600" />
          </div>
          <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-amber-700">
            {pendingCount}
          </div>
          <Link
            href="/approvals"
            className="mt-1 inline-block text-xs font-medium text-amber-700 underline"
          >
            Open Approval Inbox →
          </Link>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-rose-700">
            <span>Prevented Leakage</span>
            <DollarSign className="h-4 w-4 text-rose-600" />
          </div>
          <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-rose-700">
            {formatCents(totalExposureCents)}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Overbills, surcharges, missed rebates
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wider text-emerald-700">
            <span>Auto-Approved / Rejected</span>
            <ShieldAlert className="h-4 w-4 text-slate-500" />
          </div>
          <div className="mt-1 font-mono text-2xl font-bold tabular-nums text-slate-900">
            {autoApprovedCount} / {blockedCount}
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Deterministic hard-gate enforcement
          </div>
        </div>
      </section>

      {message && (
        <div
          className={`rounded-lg border px-4 py-3 text-sm ${
            message.kind === "success"
              ? "border-emerald-200 bg-emerald-50 text-emerald-800"
              : "border-rose-200 bg-rose-50 text-rose-800"
          }`}
        >
          {message.text}
        </div>
      )}

      {/* Upload + Sample Scenario Launcher */}
      <section className="grid gap-6 lg:grid-cols-12">
        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-5">
          <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900">
            <Upload className="h-4 w-4 text-slate-600" />
            Upload Invoice / Receipt (PDF or Image)
          </h2>
          <p className="mt-1 text-xs text-slate-600">
            Hybrid router: pdfplumber digital text or automatic SubQ Savant Vision for scanned PDFs, JPG/PNG receipts, and synonym-rich layouts.
          </p>

          <form onSubmit={handleUpload} className="mt-4 space-y-3">
            <input
              type="file"
              accept=".pdf,.png,.jpg,.jpeg,.webp,application/pdf,image/png,image/jpeg,image/webp"
              onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
              className="block w-full rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-xs text-slate-700 file:mr-3 file:rounded-md file:border-0 file:bg-slate-900 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-white"
            />
            <button
              type="submit"
              disabled={!selectedFile || busy}
              className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-slate-800 disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              {busy ? "Running P2P Compliance Flow..." : "Analyze & Validate Invoice"}
            </button>
          </form>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-7">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900">
                <FileSearch className="h-4 w-4 text-slate-600" />
                Run Real Seeded PDF Scenarios
              </h2>
              <p className="mt-0.5 text-xs text-slate-600">
                One-click execution on real multi-table ReportLab invoice PDFs stored in backend data.
              </p>
            </div>
            <button
              onClick={() => void refreshAll()}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          </div>

          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            {samples.map((s) => (
              <button
                key={s.filename}
                disabled={busy}
                onClick={() => void handleRunSample(s.filename)}
                className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-left transition hover:border-slate-400 hover:bg-white disabled:opacity-50"
              >
                <div className="min-w-0 pr-2">
                  <div className="truncate text-xs font-semibold text-slate-900">
                    {s.title}
                  </div>
                  <div className="truncate font-mono text-[11px] text-slate-500">
                    {s.scenario}
                  </div>
                </div>
                <Play className="h-3.5 w-3.5 shrink-0 text-slate-700" />
              </button>
            ))}
          </div>
        </div>
      </section>

      {/* Main Split: Invoice Ledger & Inspection Drawer */}
      <section className="grid gap-6 lg:grid-cols-12">
        <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:col-span-5">
          <div className="border-b border-slate-200 px-4 py-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Invoice Ledger
            </h2>
          </div>

          <div className="divide-y divide-slate-100">
            {loading ? (
              <div className="p-6 text-center text-sm text-slate-500">
                Loading invoices from Neon...
              </div>
            ) : invoices.length === 0 ? (
              <div className="p-6 text-center text-sm text-slate-500">
                No invoices recorded yet. Run a sample scenario above.
              </div>
            ) : (
              invoices.map((inv) => {
                const selected = selectedDetail?.id === inv.id;
                return (
                  <button
                    key={inv.id}
                    onClick={() => void handleSelectInvoice(inv.id)}
                    className={`block w-full px-4 py-3 text-left transition ${
                      selected ? "bg-slate-100" : "hover:bg-slate-50"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-sm font-semibold text-slate-900">
                        {inv.invoice_number}
                      </span>
                      <StatusBadge status={inv.status} />
                    </div>
                    <div className="mt-1 flex items-center justify-between text-xs text-slate-600">
                      <span className="font-mono">
                        {inv.vendor_code} · {inv.po_number}
                      </span>
                      <span className="font-mono font-semibold tabular-nums text-slate-900">
                        {formatCents(inv.total_cents)}
                      </span>
                    </div>
                    {inv.leakage_cents > 0 && (
                      <div className="mt-1 font-mono text-[11px] font-medium text-rose-700">
                        Leakage exposed: {formatCents(inv.leakage_cents)}
                      </div>
                    )}
                  </button>
                );
              })
            )}
          </div>
        </div>

        <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-7">
          {!selectedDetail ? (
            <div className="py-12 text-center text-sm text-slate-500">
              Select an invoice from the ledger to inspect 3-way match math, findings, and audit trail.
            </div>
          ) : (
            <div className="space-y-5">
              <div className="flex flex-wrap items-start justify-between gap-4 border-b border-slate-200 pb-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-mono text-lg font-bold text-slate-900">
                      {selectedDetail.invoice_number}
                    </h2>
                    <StatusBadge status={selectedDetail.status} />
                    <ExtractionModeBadge
                      mode={selectedDetail.match_summary_json?.llm_usage?.extraction_mode}
                    />
                  </div>
                  <p className="mt-1 font-mono text-xs text-slate-500">
                    {selectedDetail.vendor_code} · {selectedDetail.po_number} · SHA-256:{" "}
                    {selectedDetail.pdf_sha256.slice(0, 14)}…
                  </p>
                </div>

                <div className="flex items-center gap-4">
                  <div className="text-right">
                    <div className="text-xs text-slate-500">Total Billed</div>
                    <div className="font-mono text-base font-bold tabular-nums text-slate-900">
                      {formatCents(selectedDetail.total_cents)}
                    </div>
                  </div>
                  {!selectedDetail.pdf_path.startsWith("seeded://") && (
                    <a
                      href={getInvoicePdfUrl(selectedDetail.id)}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      Source PDF <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  )}
                </div>
              </div>

              {selectedDetail.match_summary_json?.audit_report?.executive_summary && (
                <div className="rounded-lg bg-slate-50 p-3.5 text-sm text-slate-800">
                  <div className="mb-1 flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-500">
                    <span>Executive Audit Brief</span>
                    <span>
                      Risk Score:{" "}
                      {selectedDetail.match_summary_json.audit_report.risk_score ?? 0}/100
                    </span>
                  </div>
                  {selectedDetail.match_summary_json.audit_report.executive_summary}
                </div>
              )}

              {selectedDetail.reviewer_note && (
                <div className="rounded-lg border border-blue-200 bg-blue-50 px-3.5 py-2.5 text-xs text-blue-900">
                  <span className="font-semibold">Controller Note: </span>
                  {selectedDetail.reviewer_note}
                </div>
              )}

              {/* Findings */}
              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Compliance Findings ({selectedDetail.findings.length})
                </h3>
                {selectedDetail.findings.length === 0 ? (
                  <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
                    Zero contract violations or billing variances detected.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {selectedDetail.findings.map((f) => (
                      <div
                        key={f.id}
                        className="rounded-lg border border-slate-200 p-3 text-xs"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono font-semibold text-slate-900">
                            [{f.severity.toUpperCase()}] {f.finding_type}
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
                )}
              </div>

              {/* 3-Way Line Match Table */}
              {Array.isArray(selectedDetail.match_summary_json?.line_matches) &&
                selectedDetail.match_summary_json.line_matches.length > 0 && (
                  <div className="space-y-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                      3-Way Line Verification (Invoice vs. PO vs. Goods Receipt)
                    </h3>
                    <div className="overflow-x-auto rounded-lg border border-slate-200">
                      <table className="min-w-full divide-y divide-slate-200 text-xs">
                        <thead className="bg-slate-50 text-slate-600">
                          <tr>
                            <th className="px-3 py-2 text-left font-semibold">SKU</th>
                            <th className="px-3 py-2 text-right font-semibold">Inv Qty</th>
                            <th className="px-3 py-2 text-right font-semibold">PO Qty</th>
                            <th className="px-3 py-2 text-right font-semibold">Rec Qty</th>
                            <th className="px-3 py-2 text-right font-semibold">Variance</th>
                            <th className="px-3 py-2 text-left font-semibold">Issue</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {selectedDetail.match_summary_json.line_matches.map(
                            (lm, idx) => (
                              <tr key={`${lm.sku}-${idx}`}>
                                <td className="px-3 py-2 font-mono font-medium text-slate-900">
                                  {lm.sku}
                                </td>
                                <td className="px-3 py-2 text-right font-mono tabular-nums">
                                  {lm.invoiced_qty}
                                </td>
                                <td className="px-3 py-2 text-right font-mono tabular-nums">
                                  {lm.po_qty}
                                </td>
                                <td className="px-3 py-2 text-right font-mono tabular-nums">
                                  {lm.received_qty}
                                </td>
                                <td
                                  className={`px-3 py-2 text-right font-mono font-semibold tabular-nums ${
                                    lm.variance_cents > 0
                                      ? "text-rose-700"
                                      : "text-slate-700"
                                  }`}
                                >
                                  {formatCents(lm.variance_cents)}
                                </td>
                                <td className="px-3 py-2 font-mono text-slate-600">
                                  {lm.issue}
                                </td>
                              </tr>
                            )
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

              {selectedDetail.status === "awaiting_controller" && (
                <div className="flex items-center justify-between rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                  <span>
                    This Flow execution is paused in Neon waiting for Controller decision.
                  </span>
                  <Link
                    href="/approvals"
                    className="rounded-md bg-amber-600 px-3 py-1.5 font-medium text-white hover:bg-amber-700"
                  >
                    Resolve in Approvals Inbox →
                  </Link>
                </div>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
