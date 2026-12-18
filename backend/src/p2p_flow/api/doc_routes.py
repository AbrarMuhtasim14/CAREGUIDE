"""Task 4 REST API router for universal Document Intelligence, search, corrections, jobs, and cross-verification."""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session, selectinload

from p2p_flow.config import Settings, get_settings
from p2p_flow.db.engine import get_db
from p2p_flow.db.models import (
    CrossVerificationRecord,
    DocumentJob,
    DocumentProcessingEvent,
    DocumentRecord,
)
from p2p_flow.doc_intel.pipeline import (
    apply_manual_correction,
    process_document_record,
    rag_query_documents,
    run_and_store_cross_verification,
    run_job_background,
    search_documents,
)
from p2p_flow.tools.pdf_parser import (
    SUPPORTED_IMAGE_SUFFIXES,
    SUPPORTED_SPREADSHEET_SUFFIXES,
    SUPPORTED_UPLOAD_SUFFIXES,
    compute_file_sha256,
    detect_upload_media_type,
)

doc_router = APIRouter(tags=["document-intelligence"])


class DocumentSummaryOut(BaseModel):
    id: int
    doc_uuid: str
    job_uuid: str | None = None
    filename: str
    file_kind: str
    mime_type: str
    file_size_bytes: int
    page_count: int
    pages_processed: int
    sheet_names: list[str]
    processing_status: str
    extraction_mode: str
    invoice_number: str | None
    invoice_date: str | None
    supplier_name: str | None
    customer_name: str | None
    currency: str | None
    subtotal_cents: int | None
    tax_cents: int | None
    total_cents: int | None
    needs_review: bool
    review_status: str
    validation_error_count: int
    processing_time_ms: int
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ProcessingEventOut(BaseModel):
    id: int
    stage: str
    status: str
    actor: str
    details_json: dict[str, Any]
    created_at: datetime


class DocumentDetailOut(DocumentSummaryOut):
    sha256: str
    extracted_text: str
    extracted_json: dict[str, Any]
    spreadsheet_rows_json: list[dict[str, Any]]
    validation_errors_json: list[dict[str, Any]]
    reviewer_note: str | None
    llm_usage_json: dict[str, Any]
    events: list[ProcessingEventOut]


class JobOut(BaseModel):
    id: int
    job_uuid: str
    status: str
    total_files: int
    completed_files: int
    failed_files: int
    total_pages: int
    pages_processed: int
    progress_pct: float
    error_message: str | None
    document_ids: list[int]
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class BatchUploadResponse(BaseModel):
    job: JobOut
    documents: list[DocumentSummaryOut]


class DocumentCorrectionIn(BaseModel):
    invoice_number: str | None = None
    invoice_date: str | None = None
    due_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: float | None = None
    tax: float | None = None
    total: float | None = None
    payment_terms: str | None = None
    notes: str | None = None
    line_items: list[dict[str, Any]] | None = None
    reviewer_note: str | None = Field(default=None, max_length=2000)
    review_status: Literal["pending", "approved", "corrected", "rejected"] = "corrected"


class SearchHitOut(BaseModel):
    document: DocumentSummaryOut
    score: float
    match_mode: str
    matched_snippet: str
    page_start: int


class RagQueryIn(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    document_id: int | None = None
    top_k: int = Field(default=5, ge=1, le=20)


class CrossVerifyIn(BaseModel):
    source_document_id: int
    target_document_id: int


class CrossVerificationOut(BaseModel):
    id: int
    verification_uuid: str
    mode: str
    source_document_id: int
    target_document_id: int
    status: str
    discrepancy_count: int
    total_variance_cents: int
    summary_json: dict[str, Any]
    created_at: datetime


def _serialize_doc_summary(doc: DocumentRecord) -> DocumentSummaryOut:
    return DocumentSummaryOut(
        id=doc.id,
        doc_uuid=doc.doc_uuid,
        job_uuid=doc.job.job_uuid if doc.job else None,
        filename=doc.filename,
        file_kind=doc.file_kind,
        mime_type=doc.mime_type,
        file_size_bytes=doc.file_size_bytes,
        page_count=doc.page_count,
        pages_processed=doc.pages_processed,
        sheet_names=list(doc.sheet_names_json or []),
        processing_status=doc.processing_status,
        extraction_mode=doc.extraction_mode,
        invoice_number=doc.invoice_number,
        invoice_date=doc.invoice_date,
        supplier_name=doc.supplier_name,
        customer_name=doc.customer_name,
        currency=doc.currency,
        subtotal_cents=doc.subtotal_cents,
        tax_cents=doc.tax_cents,
        total_cents=doc.total_cents,
        needs_review=doc.needs_review,
        review_status=doc.review_status,
        validation_error_count=len(doc.validation_errors_json or []),
        processing_time_ms=doc.processing_time_ms,
        error_message=doc.error_message,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def _serialize_doc_detail(doc: DocumentRecord) -> DocumentDetailOut:
    base = _serialize_doc_summary(doc)
    events = sorted(doc.events, key=lambda e: (e.created_at, e.id))
    return DocumentDetailOut(
        **base.model_dump(),
        sha256=doc.sha256,
        extracted_text=doc.extracted_text,
        extracted_json=dict(doc.extracted_json or {}),
        spreadsheet_rows_json=list(doc.spreadsheet_rows_json or []),
        validation_errors_json=list(doc.validation_errors_json or []),
        reviewer_note=doc.reviewer_note,
        llm_usage_json=dict(doc.llm_usage_json or {}),
        events=[
            ProcessingEventOut(
                id=e.id,
                stage=e.stage,
                status=e.status,
                actor=e.actor,
                details_json=dict(e.details_json or {}),
                created_at=e.created_at,
            )
            for e in events
        ],
    )


def _serialize_job(job: DocumentJob, doc_ids: list[int] | None = None) -> JobOut:
    ids = doc_ids if doc_ids is not None else [d.id for d in job.documents]
    pct = 0.0
    if job.total_files > 0:
        done = job.completed_files + job.failed_files
        pct = round((done / job.total_files) * 100.0, 1)
    return JobOut(
        id=job.id,
        job_uuid=job.job_uuid,
        status=job.status,
        total_files=job.total_files,
        completed_files=job.completed_files,
        failed_files=job.failed_files,
        total_pages=job.total_pages,
        pages_processed=job.pages_processed,
        progress_pct=pct,
        error_message=job.error_message,
        document_ids=ids,
        created_at=job.created_at,
        updated_at=job.updated_at,
        finished_at=job.finished_at,
    )


def _infer_file_kind(suffix: str) -> str:
    if suffix == ".pdf":
        return "pdf"
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        return "image"
    if suffix in SUPPORTED_SPREADSHEET_SUFFIXES:
        return "spreadsheet"
    return "other"


@doc_router.post(
    "/api/documents/upload",
    response_model=BatchUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_documents(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    async_mode: bool = Query(default=True),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> BatchUploadResponse:
    """Upload one or more PDF, image, TIFF, XLSX, XLS, or CSV files for background processing."""
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    upload_dir = settings.upload_dir.resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    job = DocumentJob(
        job_uuid=str(uuid.uuid4()),
        status="queued",
        total_files=len(files),
    )
    db.add(job)
    db.flush()

    queued_ids: list[int] = []
    created_docs: list[DocumentRecord] = []

    for up in files:
        safe_name = Path(up.filename or "document.pdf").name
        suffix = Path(safe_name).suffix.lower()
        if suffix not in SUPPORTED_UPLOAD_SUFFIXES:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported extension '{suffix}'. Allowed: PDF, PNG, JPG, WEBP, TIFF, XLSX, XLS, CSV.",
            )

        payload = await up.read()
        if len(payload) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File '{safe_name}' exceeds {settings.max_upload_mb} MB limit.",
            )

        dest = (upload_dir / f"{uuid.uuid4().hex}_{safe_name}").resolve()
        if not dest.is_relative_to(upload_dir):
            raise HTTPException(status_code=400, detail="Invalid upload filename.")
        dest.write_bytes(payload)

        media_type = detect_upload_media_type(safe_name, payload)
        doc_uuid = str(uuid.uuid4())
        file_kind = _infer_file_kind(suffix)

        if media_type is None:
            # Persist corrupted/spoofed upload as failed record instead of losing batch visibility.
            failed_doc = DocumentRecord(
                doc_uuid=doc_uuid,
                job_id=job.id,
                filename=safe_name,
                file_kind=file_kind,
                mime_type=up.content_type or "application/octet-stream",
                file_size_bytes=len(payload),
                sha256=compute_file_sha256(dest),
                storage_path=str(dest),
                processing_status="failed",
                extraction_mode="failed",
                needs_review=True,
                error_message=f"Invalid or corrupted file header for '{safe_name}'.",
            )
            db.add(failed_doc)
            db.flush()
            db.add(
                DocumentProcessingEvent(
                    document_id=failed_doc.id,
                    job_uuid=job.job_uuid,
                    stage="upload_validation",
                    status="failed",
                    actor="api",
                    details_json={"error": failed_doc.error_message},
                )
            )
            created_docs.append(failed_doc)
            continue

        doc = DocumentRecord(
            doc_uuid=doc_uuid,
            job_id=job.id,
            filename=safe_name,
            file_kind=file_kind,
            mime_type=media_type,
            file_size_bytes=len(payload),
            sha256=compute_file_sha256(dest),
            storage_path=str(dest),
            processing_status="queued",
            extraction_mode="pending",
        )
        db.add(doc)
        db.flush()
        queued_ids.append(doc.id)
        created_docs.append(doc)

    job.failed_files = sum(1 for d in created_docs if d.processing_status == "failed")
    if not queued_ids and created_docs:
        job.status = "failed"
    db.commit()

    if queued_ids:
        if async_mode:
            background_tasks.add_task(run_job_background, job.id, queued_ids, settings)
        else:
            for d_id in queued_ids:
                process_document_record(db, d_id, settings=settings, actor="api_sync")

    db.refresh(job)
    for d in created_docs:
        db.refresh(d)
    return BatchUploadResponse(
        job=_serialize_job(job, [d.id for d in created_docs]),
        documents=[_serialize_doc_summary(d) for d in created_docs],
    )


@doc_router.get("/api/jobs", response_model=list[JobOut])
def list_jobs(
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[JobOut]:
    jobs = db.scalars(
        select(DocumentJob)
        .options(selectinload(DocumentJob.documents))
        .order_by(desc(DocumentJob.created_at))
        .limit(limit)
    ).all()
    return [_serialize_job(j) for j in jobs]


@doc_router.get("/api/jobs/{job_uuid}", response_model=JobOut)
def get_job_status(job_uuid: str, db: Session = Depends(get_db)) -> JobOut:
    job = db.scalar(
        select(DocumentJob)
        .options(selectinload(DocumentJob.documents))
        .where(DocumentJob.job_uuid == job_uuid)
    )
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_uuid}' not found.")
    return _serialize_job(job)


@doc_router.post("/api/jobs/{job_uuid}/retry", response_model=JobOut)
def retry_failed_job(
    job_uuid: str,
    background_tasks: BackgroundTasks,
    async_mode: bool = Query(default=True),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JobOut:
    job = db.scalar(
        select(DocumentJob)
        .options(selectinload(DocumentJob.documents))
        .where(DocumentJob.job_uuid == job_uuid)
    )
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_uuid}' not found.")

    failed_ids = [d.id for d in job.documents if d.processing_status == "failed"]
    if not failed_ids:
        return _serialize_job(job)

    for d in job.documents:
        if d.id in failed_ids:
            d.processing_status = "queued"
            d.error_message = None
    job.status = "queued"
    job.finished_at = None
    db.commit()

    if async_mode:
        background_tasks.add_task(run_job_background, job.id, failed_ids, settings)
    else:
        for d_id in failed_ids:
            process_document_record(db, d_id, settings=settings, actor="retry_sync")

    db.refresh(job)
    return _serialize_job(job)


@doc_router.get("/api/documents/search", response_model=list[SearchHitOut])
def search_documents_endpoint(
    q: str = Query(default=""),
    mode: Literal["hybrid", "keyword", "semantic"] = Query(default="hybrid"),
    status_filter: str | None = Query(default=None, alias="status"),
    file_kind: str | None = Query(default=None),
    supplier: str | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[SearchHitOut]:
    hits = search_documents(
        db,
        q=q,
        mode=mode,
        status=status_filter,
        file_kind=file_kind,
        supplier=supplier,
        needs_review=needs_review,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        settings=settings,
    )
    return [
        SearchHitOut(
            document=_serialize_doc_summary(h["document"]),
            score=h["score"],
            match_mode=h["match_mode"],
            matched_snippet=h["matched_snippet"],
            page_start=h["page_start"],
        )
        for h in hits
    ]


@doc_router.post("/api/documents/rag-query")
def rag_query_endpoint(
    body: RagQueryIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    return rag_query_documents(
        db,
        question=body.question,
        document_id=body.document_id,
        top_k=body.top_k,
        settings=settings,
    )


@doc_router.get("/api/documents", response_model=list[DocumentSummaryOut])
def list_documents_endpoint(
    status_filter: str | None = Query(default=None, alias="status"),
    file_kind: str | None = Query(default=None),
    needs_review: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[DocumentSummaryOut]:
    stmt = (
        select(DocumentRecord)
        .options(selectinload(DocumentRecord.job))
        .order_by(desc(DocumentRecord.created_at), desc(DocumentRecord.id))
    )
    if status_filter:
        stmt = stmt.where(DocumentRecord.processing_status == status_filter)
    if file_kind:
        stmt = stmt.where(DocumentRecord.file_kind == file_kind)
    if needs_review is not None:
        stmt = stmt.where(DocumentRecord.needs_review == needs_review)
    rows = db.scalars(stmt.limit(limit).offset(offset)).all()
    return [_serialize_doc_summary(r) for r in rows]


@doc_router.get("/api/documents/{doc_id}", response_model=DocumentDetailOut)
def get_document_detail(doc_id: int, db: Session = Depends(get_db)) -> DocumentDetailOut:
    doc = db.scalar(
        select(DocumentRecord)
        .options(selectinload(DocumentRecord.job), selectinload(DocumentRecord.events))
        .where(DocumentRecord.id == doc_id)
    )
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found.")
    return _serialize_doc_detail(doc)


@doc_router.get("/api/documents/{doc_id}/status")
def get_document_status(doc_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    doc = db.scalar(
        select(DocumentRecord).options(selectinload(DocumentRecord.job)).where(DocumentRecord.id == doc_id)
    )
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found.")
    return {
        "id": doc.id,
        "doc_uuid": doc.doc_uuid,
        "job_uuid": doc.job.job_uuid if doc.job else None,
        "processing_status": doc.processing_status,
        "page_count": doc.page_count,
        "pages_processed": doc.pages_processed,
        "needs_review": doc.needs_review,
        "review_status": doc.review_status,
        "error_message": doc.error_message,
        "processing_time_ms": doc.processing_time_ms,
    }


@doc_router.get("/api/documents/{doc_id}/file")
def download_document_file(
    doc_id: int,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found.")
    resolved = Path(doc.storage_path).resolve()
    upload_root = settings.upload_dir.resolve()
    if not resolved.is_relative_to(upload_root) or not resolved.is_file():
        raise HTTPException(status_code=404, detail="Document binary not available on disk.")
    return FileResponse(path=str(resolved), media_type=doc.mime_type, filename=doc.filename)


@doc_router.patch("/api/documents/{doc_id}", response_model=DocumentDetailOut)
def correct_document_endpoint(
    doc_id: int,
    body: DocumentCorrectionIn,
    db: Session = Depends(get_db),
) -> DocumentDetailOut:
    raw = body.model_dump(exclude_unset=True)
    reviewer_note = raw.pop("reviewer_note", None)
    review_status = raw.pop("review_status", "corrected")
    try:
        apply_manual_correction(
            db,
            doc_id=doc_id,
            updates=raw,
            reviewer_note=reviewer_note,
            review_status=review_status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return get_document_detail(doc_id, db)


@doc_router.post("/api/documents/{doc_id}/reprocess", response_model=DocumentDetailOut)
def reprocess_document_endpoint(
    doc_id: int,
    background_tasks: BackgroundTasks,
    async_mode: bool = Query(default=False),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> DocumentDetailOut:
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Document {doc_id} not found.")

    if async_mode:
        doc.processing_status = "queued"
        doc.error_message = None
        db.commit()
        background_tasks.add_task(run_job_background, doc.job_id or 0, [doc.id], settings)
        return get_document_detail(doc_id, db)

    process_document_record(db, doc_id, settings=settings, actor="manual_reprocess")
    return get_document_detail(doc_id, db)


@doc_router.post("/api/cross-verify", response_model=CrossVerificationOut)
def create_cross_verification(
    body: CrossVerifyIn,
    db: Session = Depends(get_db),
) -> CrossVerificationOut:
    try:
        rec = run_and_store_cross_verification(
            db,
            source_document_id=body.source_document_id,
            target_document_id=body.target_document_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return CrossVerificationOut(
        id=rec.id,
        verification_uuid=rec.verification_uuid,
        mode=rec.mode,
        source_document_id=rec.source_document_id,
        target_document_id=rec.target_document_id,
        status=rec.status,
        discrepancy_count=rec.discrepancy_count,
        total_variance_cents=rec.total_variance_cents,
        summary_json=dict(rec.summary_json or {}),
        created_at=rec.created_at,
    )


@doc_router.get("/api/cross-verify", response_model=list[CrossVerificationOut])
def list_cross_verifications(
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[CrossVerificationOut]:
    rows = db.scalars(
        select(CrossVerificationRecord).order_by(desc(CrossVerificationRecord.created_at)).limit(limit)
    ).all()
    return [
        CrossVerificationOut(
            id=r.id,
            verification_uuid=r.verification_uuid,
            mode=r.mode,
            source_document_id=r.source_document_id,
            target_document_id=r.target_document_id,
            status=r.status,
            discrepancy_count=r.discrepancy_count,
            total_variance_cents=r.total_variance_cents,
            summary_json=dict(r.summary_json or {}),
            created_at=r.created_at,
        )
        for r in rows
    ]
