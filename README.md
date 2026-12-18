# CareGuide Document Intelligence & P2P Compliance

An AI-powered **Document Intelligence, Cross-Verification, and Procure-to-Pay (P2P) Compliance** system built with **FastAPI**, **SubQ Savant** (Multimodal Vision + strict JSON Schema reasoning), **CrewAI Flows**, **Neon Serverless Postgres (`pgvector`)**, and **Next.js 15**.

---

## Key Capabilities

1. **Multi-Format & Large-Scale Ingestion (Task 1)**
   * Supports batch uploads across **PDF, PNG, JPG, WEBP, TIFF (multi-frame), XLSX, XLS, and CSV**.
   * Streaming PDF parser (`pdfplumber` + `pypdfium2`) tested up to **1,000-page PDFs** with bounded batch rendering and per-page progress tracking.
   * Image quality assessment & preprocessing (`PIL` EXIF normalization, upscaling, autocontrast, sharpening) for poor-quality scans, plus graceful per-file failure isolation for corrupted files.
2. **Multimodal Vision & Structured Extraction (Task 2)**
   * Extracts `invoice_number`, `invoice_date`, `due_date`, `supplier_name`, `customer_name`, `currency`, `subtotal`, `tax`, `total`, `line_items`, `missing_fields`, `uncertain_fields`, and searchable `page_transcript` via **SubQ Savant (`subq-savant-1.4`)** with strict JSON Schema and nullable typing so missing values stay `null` rather than invented.
   * Deterministic spreadsheet parser (`pandas` / `openpyxl` / `xlrd`) across multiple sheets and offline deterministic fallback when `SUBQ_API_KEY` is absent.
3. **Deterministic Validation & Cross-Verification (Task 3)**
   * Exact Python `Decimal` integer-cent validation for missing required fields, negative/invalid numbers, duplicate invoices, line-item math, and `subtotal + tax == total`, flagging records for manual review.
   * **PDF ↔ PDF** and **PDF ↔ Excel/CSV** cross-verification comparing extracted fields, line items, and cent-level variances.
4. **Async REST API & Background Processing (Task 4)**
   * `POST /api/documents/upload` (`202 Accepted` batch job queuing), `GET /api/jobs/{job_uuid}`, `POST /api/jobs/{job_uuid}/retry`
   * `GET /api/documents`, `GET /api/documents/{id}`, `GET /api/documents/{id}/status`, `GET /api/documents/{id}/file`
   * `PATCH /api/documents/{id}` (manual field corrections with automatic re-validation & audit trail), `POST /api/documents/{id}/reprocess`
   * `GET /api/documents/search` (keyword, `pgvector` semantic, and hybrid modes) & `POST /api/documents/rag-query`
   * `POST /api/cross-verify` & `GET /api/cross-verify`
   * Plus original P2P 3-way match & CrewAI async HITL endpoints (`/api/invoices/*`, `/api/approvals/*`, `/api/vendors`, `/api/audit-logs`).
5. **Neon Postgres + `pgvector` RAG & Search (Task 5)**
   * Stores document metadata, extracted text, structured JSON, validation errors, processing history, cross-verifications, and **384-dim `pgvector` chunks** with **HNSW cosine** + **GIN `to_tsvector`** indexes.
6. **Next.js 15 Workbench (Task 6)**
   * **Document Workbench (`/`)**: multi-file upload, live job progress polling, hybrid/semantic search, RAG Q&A with page citations, validation error review, inline manual correction editor, and failed-job reprocessing.
   * **Cross-Verify (`/cross-verify`)**: PDF ↔ PDF and PDF ↔ Excel/CSV diff inspector.
   * **P2P Flow (`/p2p`)**, **Approvals (`/approvals`)**, and **Contracts & Audit (`/vendors`)**.
7. **Automated Testing & Labeled Evaluation (Task 7)**
   * `uv run pytest -v` (unit, persistence, 1,000-page PDF streaming, multi-frame TIFF, multi-sheet XLSX/CSV, corrupted files, API & live SubQ Vision/RAG E2E tests).
   * `uv run python scripts/evaluate_system.py` (labeled benchmark reporting field extraction accuracy, validation accuracy, processing latency, success rate, and failure rate).

---

## Local Setup

Copy `.env.example` to `.env` and populate your **Neon Postgres** (`DATABASE_URL`, `DATABASE_URL_UNPOOLED`) and **SubQ Savant** (`SUBQ_API_KEY`) credentials:

```powershell
# 1. Backend setup, pgvector migration & seed
cd backend
uv sync
uv run alembic upgrade head
uv run python scripts/generate_sample_pdfs.py
uv run python scripts/seed_neon.py

# 2. Run API (http://127.0.0.1:8000), tests & evaluation benchmark
uv run uvicorn p2p_flow.api.main:app --host 127.0.0.1 --port 8000 --reload
uv run pytest -v
uv run python scripts/evaluate_system.py

# 3. Frontend workbench (http://localhost:3000)
cd ../frontend
npm install
npm run dev
```
