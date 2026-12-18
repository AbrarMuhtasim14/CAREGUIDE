"""End-to-end async document processing, correction, reprocess, search, and RAG pipeline."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from sqlalchemy import delete, desc, func, or_, select, text
from sqlalchemy.orm import Session, selectinload

from p2p_flow.config import Settings, get_settings
from p2p_flow.db.engine import get_session_factory
from p2p_flow.db.models import (
    CrossVerificationRecord,
    DocumentChunk,
    DocumentJob,
    DocumentProcessingEvent,
    DocumentRecord,
)
from p2p_flow.doc_intel.cross_verifier import cross_verify_documents
from p2p_flow.doc_intel.embeddings import chunk_document_content, embed_text, embed_texts
from p2p_flow.doc_intel.extractor import extract_document_structured
from p2p_flow.doc_intel.schemas import ExtractedDocumentData
from p2p_flow.doc_intel.validator import validate_document_data
from p2p_flow.llm.subq_factory import build_subq_openai_client
from p2p_flow.tools.document_processor import process_any_document

logger = logging.getLogger(__name__)


def _to_cents(val: float | None) -> int | None:
    if val is None:
        return None
    try:
        dec = Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return int(dec * 100)
    except (InvalidOperation, ValueError):
        return None


def _log_event(
    db: Session,
    *,
    document_id: int,
    job_uuid: str | None,
    stage: str,
    status: str,
    actor: str = "system",
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        DocumentProcessingEvent(
            document_id=document_id,
            job_uuid=job_uuid,
            stage=stage,
            status=status,
            actor=actor,
            details_json=details or {},
        )
    )


def _refresh_job_counters(db: Session, job_id: int | None) -> None:
    if job_id is None:
        return
    job = db.get(DocumentJob, job_id)
    if job is None:
        return
    docs = list(db.scalars(select(DocumentRecord).where(DocumentRecord.job_id == job_id)).all())
    job.total_files = len(docs)
    job.completed_files = sum(
        1 for d in docs if d.processing_status in ("completed", "needs_review")
    )
    job.failed_files = sum(1 for d in docs if d.processing_status == "failed")
    job.total_pages = sum(max(1, d.page_count) for d in docs)
    job.pages_processed = sum(d.pages_processed for d in docs)

    active = any(d.processing_status in ("queued", "processing") for d in docs)
    if active:
        job.status = "processing"
    elif job.failed_files == len(docs) and len(docs) > 0:
        job.status = "failed"
        job.finished_at = datetime.now(timezone.utc)
    elif job.failed_files > 0:
        job.status = "partial_failure"
        job.finished_at = datetime.now(timezone.utc)
    else:
        job.status = "completed"
        job.finished_at = datetime.now(timezone.utc)
    db.flush()


def process_document_record(
    db: Session,
    doc_id: int,
    *,
    settings: Settings | None = None,
    use_live_llm: bool | None = None,
    actor: str = "system",
) -> DocumentRecord:
    """Process a single DocumentRecord end-to-end: parse -> extract -> validate -> chunk/embed."""
    cfg = settings or get_settings()
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise ValueError(f"DocumentRecord {doc_id} not found.")

    job_uuid = doc.job.job_uuid if doc.job else None
    t0 = time.perf_counter()
    doc.processing_status = "processing"
    doc.error_message = None
    _log_event(db, document_id=doc.id, job_uuid=job_uuid, stage="ingest", status="started", actor=actor)
    if doc.job:
        doc.job.status = "processing"
    db.commit()

    def _on_progress(done_pages: int, total_pages: int) -> None:
        try:
            doc.page_count = max(1, total_pages)
            doc.pages_processed = done_pages
            _refresh_job_counters(db, doc.job_id)
            db.commit()
        except Exception:
            db.rollback()

    try:
        processed = process_any_document(doc.storage_path, progress_cb=_on_progress)
        doc.sha256 = processed.sha256
        doc.file_kind = processed.source_kind
        doc.page_count = processed.page_count
        doc.pages_processed = processed.page_count
        doc.sheet_names_json = processed.sheet_names
        doc.spreadsheet_rows_json = processed.all_spreadsheet_rows

        extracted, mode, usage, page_transcripts = extract_document_structured(
            processed,
            settings=cfg,
            use_live_llm=use_live_llm,
            progress_cb=_on_progress,
        )

        # Combine raw parsed text + Vision transcripts so scanned documents are searchable too.
        text_parts = [processed.raw_text.strip()] if processed.raw_text.strip() else []
        for p_num, tr in sorted(page_transcripts.items()):
            if tr.strip():
                text_parts.append(f"--- VISION PAGE {p_num} ---\n{tr.strip()}")
        if not text_parts and extracted.page_transcript.strip():
            text_parts.append(extracted.page_transcript.strip())
        combined_text = "\n\n".join(text_parts)

        doc.extraction_mode = mode
        doc.extracted_text = combined_text
        doc.extracted_json = extracted.model_dump(mode="json")
        doc.llm_usage_json = usage

        doc.invoice_number = extracted.invoice_number
        doc.invoice_date = extracted.invoice_date
        doc.supplier_name = extracted.supplier_name
        doc.customer_name = extracted.customer_name
        doc.currency = extracted.currency
        doc.subtotal_cents = _to_cents(extracted.subtotal)
        doc.tax_cents = _to_cents(extracted.tax)
        doc.total_cents = _to_cents(extracted.total)

        issues, needs_review = validate_document_data(
            extracted,
            db=db,
            current_doc_id=doc.id,
            file_sha256=doc.sha256,
            quality_warnings=processed.quality_warnings,
        )
        doc.validation_errors_json = [i.model_dump(mode="json") for i in issues]
        doc.needs_review = needs_review
        doc.review_status = "pending" if needs_review else "auto_validated"
        doc.processing_status = "needs_review" if needs_review else "completed"

        # Rebuild pgvector chunks cleanly
        db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))
        summary_text = (
            f"Document: {doc.filename} | Type: {extracted.document_type} | "
            f"Invoice: {extracted.invoice_number or 'N/A'} | Date: {extracted.invoice_date or 'N/A'} | "
            f"Supplier: {extracted.supplier_name or 'N/A'} | Customer: {extracted.customer_name or 'N/A'} | "
            f"Currency: {extracted.currency or 'N/A'} | Total: {extracted.total}"
        )
        candidates = chunk_document_content(
            processed,
            structured_summary=summary_text,
            page_transcripts=page_transcripts,
        )
        if candidates:
            vectors = embed_texts([c.content_text for c in candidates], settings=cfg)
            for cand, vec in zip(candidates, vectors):
                db.add(
                    DocumentChunk(
                        document_id=doc.id,
                        chunk_index=cand.chunk_index,
                        page_start=cand.page_start,
                        page_end=cand.page_end,
                        sheet_name=cand.sheet_name,
                        content_text=cand.content_text,
                        embedding=vec,
                        metadata_json=cand.metadata,
                    )
                )

        doc.processing_time_ms = int((time.perf_counter() - t0) * 1000)
        _log_event(
            db,
            document_id=doc.id,
            job_uuid=job_uuid,
            stage="complete",
            status=doc.processing_status,
            actor=actor,
            details={
                "extraction_mode": mode,
                "page_count": doc.page_count,
                "chunks": len(candidates),
                "validation_issues": len(issues),
                "processing_time_ms": doc.processing_time_ms,
            },
        )
        _refresh_job_counters(db, doc.job_id)
        db.commit()
        db.refresh(doc)
        return doc
    except Exception as exc:
        logger.exception("Failed processing document_id=%s (%s): %s", doc.id, doc.filename, exc)
        db.rollback()
        doc = db.get(DocumentRecord, doc_id)
        if doc is not None:
            doc.processing_status = "failed"
            doc.extraction_mode = "failed"
            doc.needs_review = True
            doc.review_status = "pending"
            doc.error_message = str(exc)
            doc.processing_time_ms = int((time.perf_counter() - t0) * 1000)
            _log_event(
                db,
                document_id=doc.id,
                job_uuid=job_uuid,
                stage="error",
                status="failed",
                actor=actor,
                details={"error": str(exc)},
            )
            _refresh_job_counters(db, doc.job_id)
            db.commit()
            db.refresh(doc)
        return doc  # type: ignore[return-value]


def run_job_background(job_id: int, doc_ids: list[int], settings: Settings | None = None) -> None:
    """Background worker entrypoint executing all documents in a queued batch sequentially."""
    cfg = settings or get_settings()
    sf = get_session_factory()
    with sf() as db:
        job = db.get(DocumentJob, job_id)
        if job is not None:
            job.status = "processing"
            db.commit()

        for d_id in doc_ids:
            process_document_record(db, d_id, settings=cfg, actor="background_worker")

        _refresh_job_counters(db, job_id)
        db.commit()


def apply_manual_correction(
    db: Session,
    *,
    doc_id: int,
    updates: dict[str, Any],
    reviewer_note: str | None = None,
    review_status: str = "corrected",
) -> DocumentRecord:
    """Apply user edits to extracted fields, re-run Task 3 validation, and log audit trail."""
    doc = db.get(DocumentRecord, doc_id)
    if doc is None:
        raise ValueError(f"Document {doc_id} not found.")

    merged = dict(doc.extracted_json or {})
    for key, val in updates.items():
        if val is not None or key in updates:
            merged[key] = val

    extracted = ExtractedDocumentData.model_validate(merged)
    issues, needs_review = validate_document_data(
        extracted,
        db=db,
        current_doc_id=doc.id,
        file_sha256=doc.sha256,
    )

    doc.extracted_json = extracted.model_dump(mode="json")
    doc.invoice_number = extracted.invoice_number
    doc.invoice_date = extracted.invoice_date
    doc.supplier_name = extracted.supplier_name
    doc.customer_name = extracted.customer_name
    doc.currency = extracted.currency
    doc.subtotal_cents = _to_cents(extracted.subtotal)
    doc.tax_cents = _to_cents(extracted.tax)
    doc.total_cents = _to_cents(extracted.total)
    doc.validation_errors_json = [i.model_dump(mode="json") for i in issues]
    doc.needs_review = needs_review
    doc.review_status = review_status if review_status else ("pending" if needs_review else "corrected")
    doc.processing_status = "needs_review" if needs_review and review_status == "pending" else "completed"
    if reviewer_note is not None:
        doc.reviewer_note = reviewer_note.strip() or None

    _log_event(
        db,
        document_id=doc.id,
        job_uuid=doc.job.job_uuid if doc.job else None,
        stage="manual_correction",
        status=doc.review_status,
        actor="reviewer",
        details={
            "updated_fields": list(updates.keys()),
            "remaining_validation_issues": len(issues),
            "reviewer_note": doc.reviewer_note,
        },
    )
    db.commit()
    db.refresh(doc)
    return doc


def search_documents(
    db: Session,
    *,
    q: str = "",
    mode: str = "hybrid",
    status: str | None = None,
    file_kind: str | None = None,
    supplier: str | None = None,
    needs_review: bool | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 25,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Keyword, semantic (pgvector), and hybrid search across stored documents and chunks."""
    stmt = select(DocumentRecord)
    if status:
        stmt = stmt.where(DocumentRecord.processing_status == status)
    if file_kind:
        stmt = stmt.where(DocumentRecord.file_kind == file_kind)
    if supplier:
        stmt = stmt.where(DocumentRecord.supplier_name.ilike(f"%{supplier.strip()}%"))
    if needs_review is not None:
        stmt = stmt.where(DocumentRecord.needs_review == needs_review)
    if date_from:
        stmt = stmt.where(DocumentRecord.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(DocumentRecord.invoice_date <= date_to)

    query_text = q.strip()
    if not query_text:
        docs = list(db.scalars(stmt.order_by(desc(DocumentRecord.created_at)).limit(limit)).all())
        return [
            {
                "document": d,
                "score": 1.0,
                "match_mode": "filter",
                "matched_snippet": (d.extracted_text or "")[:240],
                "page_start": 1,
            }
            for d in docs
        ]

    filtered_ids = set(db.scalars(stmt.with_only_columns(DocumentRecord.id)).all())
    if not filtered_ids:
        return []

    scores: dict[int, float] = {}
    snippets: dict[int, tuple[str, int]] = {}

    if mode in ("keyword", "hybrid"):
        like_pat = f"%{query_text}%"
        kw_stmt = select(DocumentRecord).where(
            DocumentRecord.id.in_(filtered_ids),
            or_(
                DocumentRecord.filename.ilike(like_pat),
                DocumentRecord.invoice_number.ilike(like_pat),
                DocumentRecord.supplier_name.ilike(like_pat),
                DocumentRecord.customer_name.ilike(like_pat),
                DocumentRecord.extracted_text.ilike(like_pat),
            ),
        )
        for doc in db.scalars(kw_stmt.limit(limit * 2)).all():
            scores[doc.id] = scores.get(doc.id, 0.0) + 1.0
            pos = (doc.extracted_text or "").lower().find(query_text.lower())
            if pos >= 0:
                start = max(0, pos - 60)
                snippets[doc.id] = (doc.extracted_text[start : start + 240], 1)
            else:
                snippets[doc.id] = (
                    f"{doc.supplier_name or ''} · {doc.invoice_number or doc.filename}".strip(" ·"),
                    1,
                )

    if mode in ("semantic", "hybrid"):
        q_vec = embed_text(query_text, settings=settings)
        dist_expr = DocumentChunk.embedding.cosine_distance(q_vec)
        vec_stmt = (
            select(DocumentChunk, dist_expr.label("distance"))
            .where(DocumentChunk.document_id.in_(filtered_ids))
            .order_by(dist_expr.asc())
            .limit(limit * 3)
        )
        seen_semantic: set[int] = set()
        for rank, (chunk, dist) in enumerate(db.execute(vec_stmt).all(), start=1):
            sim = max(0.0, 1.0 - float(dist))
            if chunk.document_id not in seen_semantic:
                seen_semantic.add(chunk.document_id)
                scores[chunk.document_id] = scores.get(chunk.document_id, 0.0) + sim + (0.25 / rank)
                if chunk.document_id not in snippets:
                    snippets[chunk.document_id] = (chunk.content_text[:240], chunk.page_start)

    ranked_ids = sorted(scores.keys(), key=lambda did: scores[did], reverse=True)[:limit]
    if not ranked_ids:
        return []

    doc_map = {
        d.id: d
        for d in db.scalars(select(DocumentRecord).where(DocumentRecord.id.in_(ranked_ids))).all()
    }
    results: list[dict[str, Any]] = []
    for did in ranked_ids:
        d = doc_map.get(did)
        if d is None:
            continue
        snip, p_start = snippets.get(did, ("", 1))
        results.append(
            {
                "document": d,
                "score": round(scores[did], 4),
                "match_mode": mode,
                "matched_snippet": snip,
                "page_start": p_start,
            }
        )
    return results


def rag_query_documents(
    db: Session,
    *,
    question: str,
    document_id: int | None = None,
    top_k: int = 5,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Retrieve top pgvector document chunks and synthesize a grounded RAG answer."""
    cfg = settings or get_settings()
    q_vec = embed_text(question, settings=cfg)
    dist_expr = DocumentChunk.embedding.cosine_distance(q_vec)
    stmt = (
        select(DocumentChunk, DocumentRecord, dist_expr.label("distance"))
        .join(DocumentRecord, DocumentChunk.document_id == DocumentRecord.id)
    )
    if document_id is not None:
        stmt = stmt.where(DocumentChunk.document_id == document_id)
    rows = db.execute(stmt.order_by(dist_expr.asc()).limit(top_k)).all()

    citations = [
        {
            "document_id": doc.id,
            "filename": doc.filename,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
            "sheet_name": chunk.sheet_name,
            "similarity": round(max(0.0, 1.0 - float(dist)), 4),
            "snippet": chunk.content_text[:400],
        }
        for chunk, doc, dist in rows
    ]

    if not citations:
        return {
            "question": question,
            "answer": "No indexed document chunks matched your query.",
            "citations": [],
            "mode": "empty",
        }

    context_block = "\n\n".join(
        f"[Doc #{c['document_id']} {c['filename']} p.{c['page_start']}] {c['snippet']}"
        for c in citations
    )

    if cfg.has_live_subq_key:
        try:
            client = build_subq_openai_client(settings=cfg, timeout=60.0)
            resp = client.chat.completions.create(
                model=cfg.subq_model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Answer the user's question strictly from the retrieved document chunks. "
                            "Cite document IDs and page numbers. Never invent missing facts."
                        ),
                    },
                    {"role": "user", "content": f"Context:\n{context_block}\n\nQuestion: {question}"},
                ],
                max_tokens=16000,
                reasoning_effort="low",
            )
            answer = resp.choices[0].message.content or ""
            return {"question": question, "answer": answer, "citations": citations, "mode": "subq_rag"}
        except Exception as exc:
            logger.warning("Live RAG synthesis failed (%s); returning retrieved citations summary.", exc)

    summary_lines = [
        f"- {c['filename']} (p.{c['page_start']}, sim={c['similarity']:.2f}): {c['snippet'][:180]}"
        for c in citations[:3]
    ]
    return {
        "question": question,
        "answer": "Top retrieved evidence:\n" + "\n".join(summary_lines),
        "citations": citations,
        "mode": "extractive_rag",
    }


def run_and_store_cross_verification(
    db: Session,
    *,
    source_document_id: int,
    target_document_id: int,
) -> CrossVerificationRecord:
    """Execute PDF-PDF or PDF-Excel cross-verification and persist the report in Neon."""
    src = db.get(DocumentRecord, source_document_id)
    tgt = db.get(DocumentRecord, target_document_id)
    if src is None or tgt is None:
        raise ValueError("Both source_document_id and target_document_id must exist.")

    summary = cross_verify_documents(src, tgt)
    record = CrossVerificationRecord(
        verification_uuid=str(uuid.uuid4()),
        mode=summary.mode,
        source_document_id=src.id,
        target_document_id=tgt.id,
        status=summary.status,
        discrepancy_count=summary.discrepancy_count,
        total_variance_cents=summary.total_variance_cents,
        summary_json=summary.model_dump(mode="json"),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record
