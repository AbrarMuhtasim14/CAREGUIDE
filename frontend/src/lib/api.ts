const configuredBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL?.trim();

export const API_BASE_URL =
  configuredBaseUrl !== undefined && configuredBaseUrl !== ""
    ? configuredBaseUrl.replace(/\/+$/, "")
    : typeof window !== "undefined" &&
        !["localhost", "127.0.0.1"].includes(window.location.hostname)
      ? ""
      : "http://127.0.0.1:8000";

export interface ComplianceFinding {
  id: number;
  finding_type: string;
  severity: "info" | "warning" | "high" | "critical" | string;
  amount_impact_cents: number;
  clause_citation: string;
  explanation: string;
}

export interface LineMatchDetail {
  sku: string;
  description: string;
  invoiced_qty: number;
  po_qty: number;
  received_qty: number;
  invoiced_unit_cents: number;
  po_unit_cents: number;
  invoiced_total_cents: number;
  expected_total_cents: number;
  variance_cents: number;
  issue: string;
}

export interface AuditLogEntry {
  id: number;
  correlation_id: string;
  flow_id: string;
  invoice_id: number | null;
  actor: string;
  action: string;
  payload_sha256: string;
  details_json: Record<string, unknown>;
  created_at: string;
}

export interface InvoiceSummary {
  id: number;
  flow_id: string;
  vendor_code: string;
  po_number: string;
  invoice_number: string;
  invoice_date: string | null;
  due_date: string | null;
  subtotal_cents: number;
  tax_cents: number;
  total_cents: number;
  leakage_cents: number;
  policy_decision: string;
  status: string;
  reviewer_note: string | null;
  created_at: string;
  updated_at: string;
}

export interface InvoiceDetail extends InvoiceSummary {
  pdf_path: string;
  pdf_sha256: string;
  extracted_json: Record<string, unknown>;
  match_summary_json: {
    matched?: boolean;
    contract_number?: string;
    leakage_cents?: number;
    prohibited_surcharge_cents?: number;
    missed_rebate_cents?: number;
    potential_early_pay_savings_cents?: number;
    applicable_tier_rebate_bps?: number;
    ytd_spend_before_cents?: number;
    ytd_spend_after_cents?: number;
    line_matches?: LineMatchDetail[];
    audit_report?: {
      recommended_outcome?: string;
      risk_score?: number;
      executive_summary?: string;
      cited_contract_clauses?: string[];
      controller_action_options?: string[];
    };
    policy_evaluation?: {
      outcome?: string;
      reasons?: string[];
      hard_block?: boolean;
      requires_human_approval?: boolean;
    };
    llm_usage?: {
      mode?: string;
      extraction_mode?: string;
      source_kind?: string;
      total_tokens?: number;
      extraction?: {
        prompt_tokens?: number;
        completion_tokens?: number;
        total_tokens?: number;
        image_tokens?: number;
      };
    };
  };
  findings: ComplianceFinding[];
  audit_logs: AuditLogEntry[];
}

export interface PendingApprovalItem {
  flow_id: string;
  method_name: string;
  invoice_id: number | null;
  invoice_number: string;
  vendor_code: string;
  po_number: string;
  total_cents: number;
  leakage_cents: number;
  status: string;
  prompt_message: string;
  emit_options: string[];
  findings: ComplianceFinding[];
  executive_summary: string;
  created_at: string;
}

export interface VendorContractItem {
  id: number;
  vendor_code: string;
  name: string;
  tax_id: string;
  status: string;
  payment_terms: string;
  ytd_spend_cents: number;
  contracts: Array<{
    id: number;
    contract_number: string;
    effective_from: string;
    effective_to: string;
    early_pay_discount_bps: number;
    early_pay_days: number;
    discount_tiers_json: Array<Record<string, unknown>>;
    surcharge_rules_json: Record<string, unknown>;
  }>;
}

export interface SampleInvoiceMeta {
  filename: string;
  title: string;
  scenario: string;
}

async function handleJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: string };
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore json parse failure on error body
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export function formatCents(cents: number | null | undefined): string {
  const safe = Number.isFinite(Number(cents)) ? Number(cents) : 0;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  }).format(safe / 100);
}

export async function listInvoices(): Promise<InvoiceSummary[]> {
  const res = await fetch(`${API_BASE_URL}/api/invoices`, { cache: "no-store" });
  return handleJson<InvoiceSummary[]>(res);
}

export async function getInvoice(invoiceId: number): Promise<InvoiceDetail> {
  const res = await fetch(`${API_BASE_URL}/api/invoices/${invoiceId}`, {
    cache: "no-store",
  });
  return handleJson<InvoiceDetail>(res);
}

export async function listSampleInvoices(): Promise<SampleInvoiceMeta[]> {
  const res = await fetch(`${API_BASE_URL}/api/samples`, { cache: "no-store" });
  return handleJson<SampleInvoiceMeta[]>(res);
}

export async function uploadInvoicePdf(file: File): Promise<InvoiceDetail> {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_BASE_URL}/api/invoices/upload`, {
    method: "POST",
    body: form,
  });
  return handleJson<InvoiceDetail>(res);
}

export async function runSampleInvoice(filename: string): Promise<InvoiceDetail> {
  const res = await fetch(
    `${API_BASE_URL}/api/invoices/sample/${encodeURIComponent(filename)}`,
    { method: "POST" }
  );
  return handleJson<InvoiceDetail>(res);
}

export async function listPendingApprovals(): Promise<PendingApprovalItem[]> {
  const res = await fetch(`${API_BASE_URL}/api/approvals/pending`, {
    cache: "no-store",
  });
  return handleJson<PendingApprovalItem[]>(res);
}

export async function decideApproval(
  flowId: string,
  decision: "approved" | "disputed" | "rejected",
  reviewerNote: string
): Promise<InvoiceDetail> {
  const res = await fetch(
    `${API_BASE_URL}/api/approvals/${encodeURIComponent(flowId)}/decide`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, reviewer_note: reviewerNote }),
    }
  );
  return handleJson<InvoiceDetail>(res);
}

export async function listVendors(): Promise<VendorContractItem[]> {
  const res = await fetch(`${API_BASE_URL}/api/vendors`, { cache: "no-store" });
  return handleJson<VendorContractItem[]>(res);
}

export async function listAuditLogs(): Promise<AuditLogEntry[]> {
  const res = await fetch(`${API_BASE_URL}/api/audit-logs`, {
    cache: "no-store",
  });
  return handleJson<AuditLogEntry[]>(res);
}

export function getInvoicePdfUrl(invoiceId: number): string {
  return `${API_BASE_URL}/api/invoices/${invoiceId}/pdf`;
}

// --- Universal Document Intelligence API (Tasks 1-6) ---

export interface DocumentSummary {
  id: number;
  doc_uuid: string;
  job_uuid: string | null;
  filename: string;
  file_kind: "pdf" | "image" | "spreadsheet" | string;
  mime_type: string;
  file_size_bytes: number;
  page_count: number;
  pages_processed: number;
  sheet_names: string[];
  processing_status: "queued" | "processing" | "completed" | "needs_review" | "failed" | string;
  extraction_mode: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  currency: string | null;
  subtotal_cents: number | null;
  tax_cents: number | null;
  total_cents: number | null;
  needs_review: boolean;
  review_status: string;
  validation_error_count: number;
  processing_time_ms: number;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface ValidationIssueItem {
  code: string;
  severity: "info" | "warning" | "error" | "critical" | string;
  field: string;
  message: string;
  expected_value?: string | null;
  actual_value?: string | null;
  amount_impact_cents: number;
}

export interface DocumentLineItem {
  sku?: string | null;
  description: string;
  quantity?: number | null;
  unit_price?: number | null;
  line_total?: number | null;
  category?: string;
}

export interface DocumentDetail extends DocumentSummary {
  sha256: string;
  extracted_text: string;
  extracted_json: {
    document_type?: string;
    invoice_number?: string | null;
    invoice_date?: string | null;
    due_date?: string | null;
    supplier_name?: string | null;
    customer_name?: string | null;
    vendor_code?: string | null;
    po_number?: string | null;
    currency?: string | null;
    subtotal?: number | null;
    tax?: number | null;
    total?: number | null;
    payment_terms?: string | null;
    line_items?: DocumentLineItem[];
    missing_fields?: string[];
    uncertain_fields?: string[];
    notes?: string | null;
  };
  spreadsheet_rows_json: Array<Record<string, unknown>>;
  validation_errors_json: ValidationIssueItem[];
  reviewer_note: string | null;
  llm_usage_json: Record<string, unknown>;
  events: Array<{
    id: number;
    stage: string;
    status: string;
    actor: string;
    details_json: Record<string, unknown>;
    created_at: string;
  }>;
}

export interface JobStatus {
  id: number;
  job_uuid: string;
  status: string;
  total_files: number;
  completed_files: number;
  failed_files: number;
  total_pages: number;
  pages_processed: number;
  progress_pct: number;
  error_message: string | null;
  document_ids: number[];
  created_at: string;
  updated_at: string;
  finished_at: string | null;
}

export interface BatchUploadResponse {
  job: JobStatus;
  documents: DocumentSummary[];
}

export interface SearchHit {
  document: DocumentSummary;
  score: number;
  match_mode: string;
  matched_snippet: string;
  page_start: number;
}

export interface RagQueryResult {
  question: string;
  answer: string;
  mode: string;
  citations: Array<{
    document_id: number;
    filename: string;
    page_start: number;
    page_end: number;
    sheet_name: string | null;
    similarity: number;
    snippet: string;
  }>;
}

export interface CrossVerificationItem {
  id: number;
  verification_uuid: string;
  mode: "pdf_to_pdf" | "pdf_to_excel" | string;
  source_document_id: number;
  target_document_id: number;
  status: "matched" | "discrepancy" | "missing_counterpart" | string;
  discrepancy_count: number;
  total_variance_cents: number;
  summary_json: {
    matched_key?: string;
    field_diffs?: Array<{
      field: string;
      source_value: unknown;
      target_value: unknown;
      matched: boolean;
      note: string;
    }>;
    line_discrepancies?: Array<Record<string, unknown>>;
    notes?: string[];
  };
  created_at: string;
}

export function formatNullableCents(
  cents: number | null | undefined,
  currency: string | null | undefined = "USD"
): string {
  if (cents === null || cents === undefined) return "—";
  const safe = Number.isFinite(Number(cents)) ? Number(cents) : 0;
  try {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: currency || "USD",
    }).format(safe / 100);
  } catch {
    return `${currency || "USD"} ${(safe / 100).toFixed(2)}`;
  }
}

export async function uploadDocumentsBatch(
  files: File[],
  asyncMode = true
): Promise<BatchUploadResponse> {
  const form = new FormData();
  for (const f of files) {
    form.append("files", f);
  }
  const res = await fetch(
    `${API_BASE_URL}/api/documents/upload?async_mode=${asyncMode}`,
    {
      method: "POST",
      body: form,
    }
  );
  return handleJson<BatchUploadResponse>(res);
}

export async function getJobStatus(jobUuid: string): Promise<JobStatus> {
  const res = await fetch(
    `${API_BASE_URL}/api/jobs/${encodeURIComponent(jobUuid)}`,
    { cache: "no-store" }
  );
  return handleJson<JobStatus>(res);
}

export async function listJobs(): Promise<JobStatus[]> {
  const res = await fetch(`${API_BASE_URL}/api/jobs`, { cache: "no-store" });
  return handleJson<JobStatus[]>(res);
}

export async function retryFailedJob(jobUuid: string): Promise<JobStatus> {
  const res = await fetch(
    `${API_BASE_URL}/api/jobs/${encodeURIComponent(jobUuid)}/retry`,
    { method: "POST" }
  );
  return handleJson<JobStatus>(res);
}

export async function listDocuments(params?: {
  status?: string;
  file_kind?: string;
  needs_review?: boolean;
}): Promise<DocumentSummary[]> {
  const qs = new URLSearchParams();
  if (params?.status) qs.set("status", params.status);
  if (params?.file_kind) qs.set("file_kind", params.file_kind);
  if (params?.needs_review !== undefined) {
    qs.set("needs_review", String(params.needs_review));
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  const res = await fetch(`${API_BASE_URL}/api/documents${suffix}`, {
    cache: "no-store",
  });
  return handleJson<DocumentSummary[]>(res);
}

export async function getDocumentDetail(docId: number): Promise<DocumentDetail> {
  const res = await fetch(`${API_BASE_URL}/api/documents/${docId}`, {
    cache: "no-store",
  });
  return handleJson<DocumentDetail>(res);
}

export async function searchDocuments(params: {
  q?: string;
  mode?: "hybrid" | "keyword" | "semantic";
  status?: string;
  file_kind?: string;
  supplier?: string;
}): Promise<SearchHit[]> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.mode) qs.set("mode", params.mode);
  if (params.status) qs.set("status", params.status);
  if (params.file_kind) qs.set("file_kind", params.file_kind);
  if (params.supplier) qs.set("supplier", params.supplier);
  const res = await fetch(
    `${API_BASE_URL}/api/documents/search?${qs.toString()}`,
    { cache: "no-store" }
  );
  return handleJson<SearchHit[]>(res);
}

export async function ragQueryDocuments(
  question: string,
  documentId?: number
): Promise<RagQueryResult> {
  const res = await fetch(`${API_BASE_URL}/api/documents/rag-query`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, document_id: documentId ?? null, top_k: 5 }),
  });
  return handleJson<RagQueryResult>(res);
}

export async function correctDocument(
  docId: number,
  payload: Record<string, unknown>
): Promise<DocumentDetail> {
  const res = await fetch(`${API_BASE_URL}/api/documents/${docId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return handleJson<DocumentDetail>(res);
}

export async function reprocessDocument(docId: number): Promise<DocumentDetail> {
  const res = await fetch(`${API_BASE_URL}/api/documents/${docId}/reprocess`, {
    method: "POST",
  });
  return handleJson<DocumentDetail>(res);
}

export async function createCrossVerification(
  sourceDocumentId: number,
  targetDocumentId: number
): Promise<CrossVerificationItem> {
  const res = await fetch(`${API_BASE_URL}/api/cross-verify`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source_document_id: sourceDocumentId,
      target_document_id: targetDocumentId,
    }),
  });
  return handleJson<CrossVerificationItem>(res);
}

export async function listCrossVerifications(): Promise<CrossVerificationItem[]> {
  const res = await fetch(`${API_BASE_URL}/api/cross-verify`, {
    cache: "no-store",
  });
  return handleJson<CrossVerificationItem[]>(res);
}

export function getDocumentFileUrl(docId: number): string {
  return `${API_BASE_URL}/api/documents/${docId}/file`;
}
