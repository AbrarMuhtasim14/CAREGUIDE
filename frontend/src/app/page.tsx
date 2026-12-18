"use client";

import { FormEvent, useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Sparkles,
  Upload,
  XCircle,
} from "lucide-react";
import {
  DocumentDetail,
  DocumentSummary,
  JobStatus,
  RagQueryResult,
  SearchHit,
  correctDocument,
  formatNullableCents,
  getDocumentDetail,
  getDocumentFileUrl,
  getJobStatus,
  listDocuments,
  listJobs,
  ragQueryDocuments,
  reprocessDocument,
  retryFailedJob,
  searchDocuments,
  uploadDocumentsBatch,
} from "@/lib/api";

function DocStatusBadge({ status, needsReview }: { status: string; needsReview: boolean }) {
  const s = status.toLowerCase();
  if (s === "completed" && !needsReview) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
        <CheckCircle2 className="h-3.5 w-3.5" />
        completed
      </span>
    );
  }
  if (s === "needs_review" || needsReview) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
        <AlertTriangle className="h-3.5 w-3.5" />
        needs_review
      </span>
    );
  }
  if (s === "queued" || s === "processing") {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-semibold text-sky-800">
        <RefreshCw className="h-3.5 w-3.5 animate-spin" />
        {s}
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-rose-100 px-2.5 py-0.5 text-xs font-semibold text-rose-800">
      <XCircle className="h-3.5 w-3.5" />
      {s}
    </span>
  );
}

function FileKindIcon({ kind }: { kind: string }) {
  if (kind === "spreadsheet") return <FileSpreadsheet className="h-4 w-4 text-emerald-600" />;
  if (kind === "image") return <ImageIcon className="h-4 w-4 text-indigo-600" />;
  return <FileText className="h-4 w-4 text-slate-600" />;
}

export default function DocumentWorkbenchPage() {
  const [docs, setDocs] = useState<DocumentSummary[]>([]);
  const [jobs, setJobs] = useState<JobStatus[]>([]);
  const [selectedDoc, setSelectedDoc] = useState<DocumentDetail | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [banner, setBanner] = useState<{ kind: "success" | "error"; text: string } | null>(null);

  // Search & RAG state
  const [searchQuery, setSearchQuery] = useState("");
  const [searchMode, setSearchMode] = useState<"hybrid" | "keyword" | "semantic">("hybrid");
  const [statusFilter, setStatusFilter] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [searchHits, setSearchHits] = useState<SearchHit[] | null>(null);
  const [ragQuestion, setRagQuestion] = useState("");
  const [ragResult, setRagResult] = useState<RagQueryResult | null>(null);
  const [ragLoading, setRagLoading] = useState(false);

  // Manual correction editor state
  const [editForm, setEditForm] = useState({
    invoice_number: "",
    invoice_date: "",
    supplier_name: "",
    customer_name: "",
    currency: "",
    subtotal: "",
    tax: "",
    total: "",
    reviewer_note: "",
  });
  const [savingEdit, setSavingEdit] = useState(false);

  function syncEditor(detail: DocumentDetail | null) {
    if (!detail) return;
    const ext = detail.extracted_json || {};
    setEditForm({
      invoice_number: detail.invoice_number ?? ext.invoice_number ?? "",
      invoice_date: detail.invoice_date ?? ext.invoice_date ?? "",
      supplier_name: detail.supplier_name ?? ext.supplier_name ?? "",
      customer_name: detail.customer_name ?? ext.customer_name ?? "",
      currency: detail.currency ?? ext.currency ?? "",
      subtotal:
        ext.subtotal !== null && ext.subtotal !== undefined
          ? String(ext.subtotal)
          : detail.subtotal_cents !== null
            ? (detail.subtotal_cents / 100).toFixed(2)
            : "",
      tax:
        ext.tax !== null && ext.tax !== undefined
          ? String(ext.tax)
          : detail.tax_cents !== null
            ? (detail.tax_cents / 100).toFixed(2)
            : "",
      total:
        ext.total !== null && ext.total !== undefined
          ? String(ext.total)
          : detail.total_cents !== null
            ? (detail.total_cents / 100).toFixed(2)
            : "",
      reviewer_note: detail.reviewer_note ?? "",
    });
  }

  async function refreshAll(selectId?: number) {
    setLoading(true);
    try {
      const [docList, jobList] = await Promise.all([listDocuments(), listJobs()]);
      setDocs(docList);
      setJobs(jobList);
      const targetId = selectId ?? selectedDoc?.id ?? docList[0]?.id;
      if (targetId) {
        const detail = await getDocumentDetail(targetId);
        setSelectedDoc(detail);
        syncEditor(detail);
      } else {
        setSelectedDoc(null);
      }
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to load documents",
      });
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refreshAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Poll active background jobs automatically until all complete
  useEffect(() => {
    const activeJobs = jobs.filter((j) => j.status === "queued" || j.status === "processing");
    if (activeJobs.length === 0) return;

    const timer = setInterval(async () => {
      try {
        const updated = await Promise.all(activeJobs.map((j) => getJobStatus(j.job_uuid)));
        const stillRunning = updated.some(
          (j) => j.status === "queued" || j.status === "processing"
        );
        await refreshAll(selectedDoc?.id);
        if (!stillRunning) {
          clearInterval(timer);
        }
      } catch {
        // ignore transient polling error
      }
    }, 2000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobs, selectedDoc?.id]);

  async function handleSelectDoc(docId: number) {
    try {
      const detail = await getDocumentDetail(docId);
      setSelectedDoc(detail);
      syncEditor(detail);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to load document detail",
      });
    }
  }

  async function handleBatchUpload(e: FormEvent) {
    e.preventDefault();
    if (files.length === 0) {
      setBanner({ kind: "error", text: "Choose one or more files first." });
      return;
    }
    setUploading(true);
    setBanner(null);
    try {
      const resp = await uploadDocumentsBatch(files, true);
      setBanner({
        kind: "success",
        text: `Batch job ${resp.job.job_uuid.slice(0, 8)} queued with ${resp.documents.length} file(s). Monitoring progress...`,
      });
      setFiles([]);
      setSearchHits(null);
      await refreshAll(resp.documents[0]?.id);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Upload failed",
      });
    } finally {
      setUploading(false);
    }
  }

  async function handleSearch(e: FormEvent) {
    e.preventDefault();
    setBanner(null);
    try {
      const hits = await searchDocuments({
        q: searchQuery,
        mode: searchMode,
        status: statusFilter || undefined,
        file_kind: kindFilter || undefined,
      });
      setSearchHits(hits);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Search failed",
      });
    }
  }

  async function handleRagAsk(e: FormEvent) {
    e.preventDefault();
    if (!ragQuestion.trim()) return;
    setRagLoading(true);
    setBanner(null);
    try {
      const res = await ragQueryDocuments(ragQuestion.trim());
      setRagResult(res);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "RAG query failed",
      });
    } finally {
      setRagLoading(false);
    }
  }

  async function handleSaveCorrection(e: FormEvent) {
    e.preventDefault();
    if (!selectedDoc) return;
    setSavingEdit(true);
    setBanner(null);
    try {
      const numOrNull = (v: string) => (v.trim() === "" ? null : Number(v));
      const updated = await correctDocument(selectedDoc.id, {
        invoice_number: editForm.invoice_number.trim() || null,
        invoice_date: editForm.invoice_date.trim() || null,
        supplier_name: editForm.supplier_name.trim() || null,
        customer_name: editForm.customer_name.trim() || null,
        currency: editForm.currency.trim() || null,
        subtotal: numOrNull(editForm.subtotal),
        tax: numOrNull(editForm.tax),
        total: numOrNull(editForm.total),
        reviewer_note: editForm.reviewer_note.trim() || null,
        review_status: "corrected",
      });
      setSelectedDoc(updated);
      syncEditor(updated);
      setBanner({
        kind: "success",
        text: `Saved manual corrections & re-validated Document #${updated.id} (${updated.validation_error_count} remaining warning/error).`,
      });
      await refreshAll(updated.id);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Correction failed",
      });
    } finally {
      setSavingEdit(false);
    }
  }

  async function handleReprocess(docId: number) {
    setBanner(null);
    try {
      const updated = await reprocessDocument(docId);
      setSelectedDoc(updated);
      syncEditor(updated);
      setBanner({
        kind: "success",
        text: `Reprocessed Document #${updated.id} → status: ${updated.processing_status}.`,
      });
      await refreshAll(updated.id);
    } catch (err) {
      setBanner({
        kind: "error",
        text: err instanceof Error ? err.message : "Reprocess failed",
      });
    }
  }

  const displayedDocs: Array<{ doc: DocumentSummary; snippet?: string; score?: number }> =
    searchHits !== null
      ? searchHits.map((h) => ({ doc: h.document, snippet: h.matched_snippet, score: h.score }))
      : docs.map((d) => ({ doc: d }));

  const latestJob = jobs[0];

  return (
    <div className="space-y-6">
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

      {/* Upload & Job Progress Row */}
      <div className="grid gap-6 lg:grid-cols-12">
        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-6">
          <h1 className="text-lg font-bold text-slate-900">
            Multi-Format Document Ingestion
          </h1>
          <p className="mt-1 text-xs text-slate-500">
            Upload multiple PDFs (including scanned &amp; multi-page), JPG, PNG, TIFF, XLSX, XLS, or CSV files for background extraction &amp; validation.
          </p>

          <form onSubmit={handleBatchUpload} className="mt-4 flex flex-wrap items-center gap-3">
            <input
              type="file"
              multiple
              accept=".pdf,.png,.jpg,.jpeg,.webp,.tiff,.tif,.xlsx,.xls,.csv"
              onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
              className="block w-full flex-1 rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-xs text-slate-700 file:mr-3 file:rounded-md file:border-0 file:bg-slate-900 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-white"
            />
            <button
              type="submit"
              disabled={uploading || files.length === 0}
              className="inline-flex items-center gap-2 rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
            >
              <Upload className="h-4 w-4" />
              {uploading ? "Queueing..." : `Upload (${files.length || 0})`}
            </button>
          </form>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-6">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-slate-900">
              Background Processing Queue
            </h2>
            <button
              onClick={() => void refreshAll()}
              className="inline-flex items-center gap-1 rounded border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Refresh
            </button>
          </div>

          {latestJob ? (
            <div className="mt-3 space-y-2 text-xs">
              <div className="flex items-center justify-between text-slate-600">
                <span className="font-mono">
                  Job {latestJob.job_uuid.slice(0, 8)} ·{" "}
                  <strong className="text-slate-900">{latestJob.status}</strong>
                </span>
                <span>
                  {latestJob.completed_files}/{latestJob.total_files} ok ·{" "}
                  {latestJob.failed_files} failed · {latestJob.pages_processed}/
                  {latestJob.total_pages} pages
                </span>
              </div>
              <div className="h-2 w-full overflow-hidden rounded-full bg-slate-100">
                <div
                  className={`h-full transition-all ${
                    latestJob.failed_files > 0 ? "bg-amber-500" : "bg-emerald-500"
                  }`}
                  style={{ width: `${latestJob.progress_pct}%` }}
                />
              </div>
              {latestJob.failed_files > 0 && (
                <button
                  onClick={async () => {
                    await retryFailedJob(latestJob.job_uuid);
                    await refreshAll();
                  }}
                  className="inline-flex items-center gap-1 rounded bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-700"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Retry Failed Files
                </button>
              )}
            </div>
          ) : (
            <p className="mt-4 text-xs text-slate-500">No batch jobs queued yet.</p>
          )}
        </section>
      </div>

      {/* Search & RAG Query Row */}
      <div className="grid gap-6 lg:grid-cols-12">
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-7">
          <form onSubmit={handleSearch} className="flex flex-wrap items-center gap-2">
            <div className="relative min-w-[200px] flex-1">
              <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search invoice #, supplier, customer, or semantic concept..."
                className="w-full rounded-lg border border-slate-300 py-1.5 pl-8 pr-3 text-xs"
              />
            </div>
            <select
              value={searchMode}
              onChange={(e) => setSearchMode(e.target.value as "hybrid" | "keyword" | "semantic")}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            >
              <option value="hybrid">Hybrid (FTS + Vector)</option>
              <option value="keyword">Keyword</option>
              <option value="semantic">Semantic (pgvector)</option>
            </select>
            <select
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            >
              <option value="">All types</option>
              <option value="pdf">PDF</option>
              <option value="image">Image / TIFF</option>
              <option value="spreadsheet">Excel / CSV</option>
            </select>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            >
              <option value="">All statuses</option>
              <option value="completed">completed</option>
              <option value="needs_review">needs_review</option>
              <option value="failed">failed</option>
            </select>
            <button
              type="submit"
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800"
            >
              Search
            </button>
            {searchHits !== null && (
              <button
                type="button"
                onClick={() => {
                  setSearchHits(null);
                  setSearchQuery("");
                }}
                className="rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
              >
                Clear
              </button>
            )}
          </form>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm lg:col-span-5">
          <form onSubmit={handleRagAsk} className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 shrink-0 text-indigo-600" />
            <input
              type="text"
              value={ragQuestion}
              onChange={(e) => setRagQuestion(e.target.value)}
              placeholder="Ask RAG across all uploaded PDFs & spreadsheets..."
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-xs"
            />
            <button
              type="submit"
              disabled={ragLoading}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50"
            >
              {ragLoading ? "Thinking..." : "Ask RAG"}
            </button>
          </form>
          {ragResult && (
            <div className="mt-3 rounded-lg border border-indigo-100 bg-indigo-50/50 p-3 text-xs text-slate-800">
              <p className="whitespace-pre-line font-medium">{ragResult.answer}</p>
              {ragResult.citations.length > 0 && (
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {ragResult.citations.map((c, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => void handleSelectDoc(c.document_id)}
                      className="rounded bg-white px-2 py-0.5 font-mono text-[11px] text-indigo-700 ring-1 ring-indigo-200 hover:bg-indigo-100"
                    >
                      #{c.document_id} {c.filename} p.{c.page_start} ({Math.round(c.similarity * 100)}%)
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      </div>

      {/* Main Split: Document Queue & Inspector */}
      <div className="grid gap-6 lg:grid-cols-12">
        <section className="rounded-xl border border-slate-200 bg-white shadow-sm lg:col-span-5">
          <div className="border-b border-slate-200 px-4 py-3">
            <h2 className="text-sm font-semibold text-slate-900">
              Processed Documents ({displayedDocs.length})
            </h2>
          </div>

          {loading ? (
            <div className="p-6 text-center text-xs text-slate-500">Loading documents...</div>
          ) : displayedDocs.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-500">
              No matching documents yet. Upload PDFs, images, TIFFs, or Excel/CSV files above.
            </div>
          ) : (
            <div className="max-h-[700px] divide-y divide-slate-100 overflow-y-auto">
              {displayedDocs.map(({ doc, snippet, score }) => {
                const active = selectedDoc?.id === doc.id;
                return (
                  <button
                    key={doc.id}
                    type="button"
                    onClick={() => void handleSelectDoc(doc.id)}
                    className={`w-full px-4 py-3 text-left transition hover:bg-slate-50 ${
                      active ? "bg-slate-100" : ""
                    }`}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex items-center gap-2 truncate">
                        <FileKindIcon kind={doc.file_kind} />
                        <span className="truncate text-xs font-semibold text-slate-900">
                          {doc.filename}
                        </span>
                      </div>
                      <DocStatusBadge
                        status={doc.processing_status}
                        needsReview={doc.needs_review}
                      />
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                      <span>
                        {doc.invoice_number || "No Inv #"} · {doc.supplier_name || "Unknown supplier"}
                      </span>
                      <span className="font-mono font-semibold text-slate-800">
                        {formatNullableCents(doc.total_cents, doc.currency)}
                      </span>
                    </div>
                    <div className="mt-1 flex items-center justify-between text-[11px] text-slate-400">
                      <span>
                        {doc.page_count}p · {doc.extraction_mode} · {doc.validation_error_count} issue(s)
                      </span>
                      {score !== undefined && <span>score: {score.toFixed(2)}</span>}
                    </div>
                    {snippet && (
                      <p className="mt-1 line-clamp-2 rounded bg-slate-50 p-1.5 text-[11px] text-slate-600">
                        {snippet}
                      </p>
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm lg:col-span-7">
          {!selectedDoc ? (
            <div className="py-16 text-center text-sm text-slate-500">
              Select a document to inspect extracted fields, validation errors, and edit values.
            </div>
          ) : (
            <div className="space-y-5">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-bold text-slate-900">
                      #{selectedDoc.id} · {selectedDoc.filename}
                    </h2>
                    <DocStatusBadge
                      status={selectedDoc.processing_status}
                      needsReview={selectedDoc.needs_review}
                    />
                  </div>
                  <p className="mt-1 font-mono text-[11px] text-slate-500">
                    mode={selectedDoc.extraction_mode} · pages={selectedDoc.page_count} · time={selectedDoc.processing_time_ms}ms · sha256={selectedDoc.sha256.slice(0, 12)}
                  </p>
                </div>

                <div className="flex flex-wrap gap-2">
                  <a
                    href={getDocumentFileUrl(selectedDoc.id)}
                    target="_blank"
                    rel="noreferrer"
                    className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    Open File
                  </a>
                  <button
                    type="button"
                    onClick={() => void handleReprocess(selectedDoc.id)}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <RotateCcw className="h-3.5 w-3.5" />
                    Reprocess
                  </button>
                </div>
              </div>

              {selectedDoc.error_message && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
                  <strong>Processing Error:</strong> {selectedDoc.error_message}
                </div>
              )}

              {/* Validation Errors */}
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Validation Checks ({selectedDoc.validation_errors_json.length})
                </h3>
                {selectedDoc.validation_errors_json.length === 0 ? (
                  <p className="mt-2 rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
                    All validation rules passed with zero discrepancies.
                  </p>
                ) : (
                  <div className="mt-2 space-y-2">
                    {selectedDoc.validation_errors_json.map((err, i) => (
                      <div
                        key={i}
                        className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900"
                      >
                        <div className="flex items-center justify-between font-semibold">
                          <span>
                            [{err.severity.toUpperCase()}] {err.code} ({err.field})
                          </span>
                          {err.amount_impact_cents > 0 && (
                            <span className="font-mono">
                              {formatNullableCents(err.amount_impact_cents, selectedDoc.currency)}
                            </span>
                          )}
                        </div>
                        <p className="mt-0.5 text-amber-800">{err.message}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Manual Correction Editor */}
              <form
                onSubmit={handleSaveCorrection}
                className="space-y-3 rounded-xl border border-slate-200 bg-slate-50 p-4"
              >
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-700">
                    Extracted Fields &amp; Manual Correction
                  </h3>
                  <span className="font-mono text-[11px] text-slate-500">
                    review_status: {selectedDoc.review_status}
                  </span>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="block text-xs">
                    <span className="text-slate-600">Invoice Number</span>
                    <input
                      value={editForm.invoice_number}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, invoice_number: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Invoice Date (YYYY-MM-DD)</span>
                    <input
                      value={editForm.invoice_date}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, invoice_date: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Supplier Name</span>
                    <input
                      value={editForm.supplier_name}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, supplier_name: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Customer Name</span>
                    <input
                      value={editForm.customer_name}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, customer_name: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Currency</span>
                    <input
                      value={editForm.currency}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, currency: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Subtotal</span>
                    <input
                      value={editForm.subtotal}
                      onChange={(e) =>
                        setEditForm((p) => ({ ...p, subtotal: e.target.value }))
                      }
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Tax</span>
                    <input
                      value={editForm.tax}
                      onChange={(e) => setEditForm((p) => ({ ...p, tax: e.target.value }))}
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                  <label className="block text-xs">
                    <span className="text-slate-600">Total</span>
                    <input
                      value={editForm.total}
                      onChange={(e) => setEditForm((p) => ({ ...p, total: e.target.value }))}
                      className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                    />
                  </label>
                </div>

                <label className="block text-xs">
                  <span className="text-slate-600">Reviewer Note</span>
                  <input
                    value={editForm.reviewer_note}
                    onChange={(e) =>
                      setEditForm((p) => ({ ...p, reviewer_note: e.target.value }))
                    }
                    placeholder="Reason for manual correction..."
                    className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                  />
                </label>

                <button
                  type="submit"
                  disabled={savingEdit}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  <Save className="h-3.5 w-3.5" />
                  {savingEdit ? "Saving & Re-validating..." : "Save Corrections & Re-Validate"}
                </button>
              </form>

              {/* Line Items Table */}
              {(selectedDoc.extracted_json?.line_items?.length ?? 0) > 0 && (
                <div>
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                    Extracted Line Items ({selectedDoc.extracted_json.line_items?.length})
                  </h3>
                  <div className="mt-2 overflow-x-auto rounded-lg border border-slate-200">
                    <table className="min-w-full divide-y divide-slate-200 text-xs">
                      <thead className="bg-slate-50 text-slate-600">
                        <tr>
                          <th className="px-3 py-2 text-left">SKU</th>
                          <th className="px-3 py-2 text-left">Description</th>
                          <th className="px-3 py-2 text-right">Qty</th>
                          <th className="px-3 py-2 text-right">Unit</th>
                          <th className="px-3 py-2 text-right">Total</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {selectedDoc.extracted_json.line_items?.map((li, idx) => (
                          <tr key={idx}>
                            <td className="px-3 py-1.5 font-mono">{li.sku || "—"}</td>
                            <td className="px-3 py-1.5">{li.description}</td>
                            <td className="px-3 py-1.5 text-right">{li.quantity ?? "—"}</td>
                            <td className="px-3 py-1.5 text-right">{li.unit_price ?? "—"}</td>
                            <td className="px-3 py-1.5 text-right font-mono">
                              {li.line_total ?? "—"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Extracted Raw Text / Sheets Preview */}
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                  Extracted Text / Sheet Content
                </h3>
                <pre className="mt-2 max-h-56 overflow-auto rounded-lg border border-slate-200 bg-slate-950 p-3 font-mono text-[11px] text-slate-100">
                  {selectedDoc.extracted_text || "(No extracted text)"}
                </pre>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
