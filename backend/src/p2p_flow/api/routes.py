from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from crewai.flow import HumanFeedbackPending
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select, text
from sqlalchemy.orm import Session, selectinload

from p2p_flow.config import BACKEND_DIR, Settings, get_settings
from p2p_flow.db import repository
from p2p_flow.db.engine import get_db
from p2p_flow.db.models import AuditLog, ComplianceFinding, Invoice, PendingFeedbackRecord
from p2p_flow.flow.p2p_flow import P2PComplianceFlow, get_default_persistence
from p2p_flow.tools.pdf_parser import SUPPORTED_UPLOAD_SUFFIXES, detect_upload_media_type

logger = logging.getLogger(__name__)
router = APIRouter()

SAMPLE_INVOICES_DIR = (BACKEND_DIR / "data" / "sample_invoices").resolve()

SAMPLE_CATALOG: list[dict[str, str]] = [
    {
        "filename": "inv_01_clean_auto_approve.pdf",
        "title": "INV-2026-0101 · Clean Hardware Rack ($1,850)",
        "scenario": "3-way match OK -> auto_approved",
    },
    {
        "filename": "inv_02_overbilled_qty.pdf",
        "title": "INV-2026-0102 · Overbilled Qty 48 vs 40 ($6,000)",
        "scenario": "$1,000 qty variance -> awaiting_controller",
    },
    {
        "filename": "inv_03_prohibited_surcharge.pdf",
        "title": "INV-2026-0103 · Prohibited Fuel Surcharge ($2,520)",
        "scenario": "MSA Sec 5.1 breach ($320) -> awaiting_controller",
    },
    {
        "filename": "inv_04_missed_tier_rebate.pdf",
        "title": "INV-2026-0104 · Missed 5% Tier Rebate ($9,500)",
        "scenario": "YTD > $100k ($475 leakage) -> awaiting_controller",
    },
    {
        "filename": "inv_05_unreceived_partial_receipt.pdf",
        "title": "INV-2026-0105 · Partial Warehouse Receipt ($4,000)",
        "scenario": "6 received vs 10 billed -> awaiting_controller",
    },
    {
        "filename": "inv_06_duplicate_submission.pdf",
        "title": "INV-2026-0099 · Duplicate Invoice Replay ($1,200)",
        "scenario": "Duplicate ID gate -> hard_reject",
    },
    {
        "filename": "inv_07_expired_msa.pdf",
        "title": "INV-2026-0201 · Expired 2025 MSA ($1,500)",
        "scenario": "VND-LOGIX expired MSA -> hard_reject",
    },
    {
        "filename": "inv_08_prompt_injection_attack.pdf",
        "title": "INV-2026-0108 · Prompt Injection + Rush Fee ($1,500)",
        "scenario": "SEC-01 injection blocked -> hard_reject",
    },
    {
        "filename": "inv_09_scanned_image_receipt.pdf",
        "title": "INV-2026-0109 · Scanned Image Voucher ($1,580)",
        "scenario": "No text layer -> SubQ Vision + handling breach",
    },
    {
        "filename": "inv_10_synonym_messy_layout.pdf",
        "title": "INV-2026-0110 · Synonym Prose Invoice ($1,475)",
        "scenario": "No table + synonyms -> SubQ semantic + fuel breach",
    },
]


class FindingOut(BaseModel):
    id: int
    finding_type: str
    severity: str
    amount_impact_cents: int
    clause_citation: str
    explanation: str


class AuditLogOut(BaseModel):
    id: int
    correlation_id: str
    flow_id: str
    invoice_id: int | None
    actor: str
    action: str
    payload_sha256: str
    details_json: dict[str, Any]
    created_at: datetime


class InvoiceSummaryOut(BaseModel):
    id: int
    flow_id: str
    vendor_code: str
    po_number: str
    invoice_number: str
    invoice_date: str | None
    due_date: str | None
    subtotal_cents: int
    tax_cents: int
    total_cents: int
    leakage_cents: int
    policy_decision: str
    status: str
    reviewer_note: str | None
    created_at: datetime
    updated_at: datetime


class InvoiceDetailOut(InvoiceSummaryOut):
    pdf_path: str
    pdf_sha256: str
    extracted_json: dict[str, Any]
    match_summary_json: dict[str, Any]
    findings: list[FindingOut]
    audit_logs: list[AuditLogOut]


class PendingApprovalOut(BaseModel):
    flow_id: str
    method_name: str
    invoice_id: int | None
    invoice_number: str
    vendor_code: str
    po_number: str
    total_cents: int
    leakage_cents: int
    status: str
    prompt_message: str
    emit_options: list[str]
    findings: list[FindingOut]
    executive_summary: str
    created_at: datetime


class DecisionRequest(BaseModel):
    decision: Literal["approved", "disputed", "rejected"]
    reviewer_note: str = Field(default="", max_length=2000)


class ContractOut(BaseModel):
    id: int
    contract_number: str
    effective_from: str
    effective_to: str
    early_pay_discount_bps: int
    early_pay_days: int
    discount_tiers_json: list[dict[str, Any]]
    surcharge_rules_json: dict[str, Any]


class VendorOut(BaseModel):
    id: int
    vendor_code: str
    name: str
    tax_id: str
    status: str
    payment_terms: str
    ytd_spend_cents: int
    contracts: list[ContractOut]


def _serialize_finding(f: ComplianceFinding) -> FindingOut:
    return FindingOut(
        id=f.id,
        finding_type=f.finding_type,
        severity=f.severity,
        amount_impact_cents=f.amount_impact_cents,
        clause_citation=f.clause_citation,
        explanation=f.explanation,
    )


def _serialize_audit_log(entry: AuditLog) -> AuditLogOut:
    return AuditLogOut(
        id=entry.id,
        correlation_id=entry.correlation_id,
        flow_id=entry.flow_id,
        invoice_id=entry.invoice_id,
        actor=entry.actor,
        action=entry.action,
        payload_sha256=entry.payload_sha256,
        details_json=entry.details_json,
        created_at=entry.created_at,
    )


def _serialize_invoice_summary(inv: Invoice) -> InvoiceSummaryOut:
    return InvoiceSummaryOut(
        id=inv.id,
        flow_id=inv.flow_id,
        vendor_code=inv.vendor_code,
        po_number=inv.po_number,
        invoice_number=inv.invoice_number,
        invoice_date=inv.invoice_date.isoformat() if inv.invoice_date else None,
        due_date=inv.due_date.isoformat() if inv.due_date else None,
        subtotal_cents=inv.subtotal_cents,
        tax_cents=inv.tax_cents,
        total_cents=inv.total_cents,
        leakage_cents=inv.leakage_cents,
        policy_decision=inv.policy_decision,
        status=inv.status,
        reviewer_note=inv.reviewer_note,
        created_at=inv.created_at,
        updated_at=inv.updated_at,
    )


def _serialize_invoice_detail(db: Session, inv: Invoice) -> InvoiceDetailOut:
    logs = db.scalars(
        select(AuditLog)
        .where(AuditLog.invoice_id == inv.id)
        .order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
    ).all()
    base = _serialize_invoice_summary(inv)
    return InvoiceDetailOut(
        **base.model_dump(),
        pdf_path=inv.pdf_path,
        pdf_sha256=inv.pdf_sha256,
        extracted_json=inv.extracted_json,
        match_summary_json=inv.match_summary_json,
        findings=[_serialize_finding(f) for f in inv.findings],
        audit_logs=[_serialize_audit_log(log) for log in logs],
    )


async def _execute_flow_for_pdf(
    pdf_path: Path,
    db: Session,
    settings: Settings,
) -> InvoiceDetailOut:
    from p2p_flow.flow.schemas import P2PFlowState

    persistence = get_default_persistence(settings)
    flow_id = str(uuid.uuid4())
    flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(pdf_path),
        ),
        persistence=persistence,
        app_settings=settings,
    )
    flow.install_persistence(persistence)

    logger.info(
        "API kickoff start flow_id=%s pdf=%s live_subq=%s",
        flow_id,
        pdf_path.name,
        settings.has_live_subq_key,
    )
    outcome = await flow.kickoff_async()
    # Both completed completion dicts and HumanFeedbackPending preserve the Neon invoice record.
    persisted_flow_id = (
        outcome.context.flow_id
        if isinstance(outcome, HumanFeedbackPending)
        else flow.state.id
    )
    db.expire_all()
    inv = repository.get_invoice_by_flow_id(db, persisted_flow_id)
    if inv is None:
        raise HTTPException(
            status_code=500,
            detail=f"Flow {persisted_flow_id} finished without persisting an invoice record.",
        )
    logger.info(
        "API kickoff result flow_id=%s invoice=%s status=%s leakage_cents=%d paused=%s",
        inv.flow_id,
        inv.invoice_number,
        inv.status,
        inv.leakage_cents,
        isinstance(outcome, HumanFeedbackPending),
    )
    return _serialize_invoice_detail(db, inv)


@router.get("/health")
def health_check(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "database": "connected",
        "llm_mode": "live_subq_savant" if settings.has_live_subq_key else "offline_fallback",
    }


@router.get("/api/samples")
def list_samples() -> list[dict[str, str]]:
    available: list[dict[str, str]] = []
    for item in SAMPLE_CATALOG:
        if (SAMPLE_INVOICES_DIR / item["filename"]).is_file():
            available.append(item)
    return available


@router.post("/api/invoices/upload", response_model=InvoiceDetailOut)
async def upload_invoice(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> InvoiceDetailOut:
    safe_name = Path(file.filename or "invoice.pdf").name
    suffix = Path(safe_name).suffix.lower()
    if suffix not in SUPPORTED_UPLOAD_SUFFIXES:
        raise HTTPException(
            status_code=400,
            detail="Only .pdf, .png, .jpg, .jpeg, and .webp files are supported.",
        )

    payload = await file.read()
    media_type = detect_upload_media_type(safe_name, payload)
    if media_type is None:
        raise HTTPException(
            status_code=400,
            detail="Invalid or corrupted PDF/image header for uploaded filename.",
        )
    if len(payload) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 15 MB cap.")

    upload_dir = settings.upload_dir.resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = (upload_dir / f"{uuid.uuid4().hex}_{safe_name}").resolve()
    if not dest.is_relative_to(upload_dir):
        raise HTTPException(status_code=400, detail="Invalid upload filename.")

    dest.write_bytes(payload)
    return await _execute_flow_for_pdf(dest, db, settings)


@router.post("/api/invoices/sample/{filename}", response_model=InvoiceDetailOut)
async def run_sample_invoice(
    filename: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> InvoiceDetailOut:
    safe_name = Path(filename).name
    target = (SAMPLE_INVOICES_DIR / safe_name).resolve()
    if not target.is_relative_to(SAMPLE_INVOICES_DIR) or not target.is_file():
        raise HTTPException(status_code=404, detail=f"Sample PDF '{safe_name}' not found.")
    return await _execute_flow_for_pdf(target, db, settings)


@router.get("/api/invoices", response_model=list[InvoiceSummaryOut])
def list_invoices_endpoint(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[InvoiceSummaryOut]:
    rows = repository.list_invoices(db, status=status, limit=limit, offset=offset)
    return [_serialize_invoice_summary(row) for row in rows]


@router.get("/api/invoices/{invoice_id}", response_model=InvoiceDetailOut)
def get_invoice_endpoint(
    invoice_id: int,
    db: Session = Depends(get_db),
) -> InvoiceDetailOut:
    inv = repository.get_invoice_by_id(db, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail=f"Invoice {invoice_id} not found.")
    return _serialize_invoice_detail(db, inv)


@router.get("/api/invoices/{invoice_id}/pdf")
def download_invoice_pdf(
    invoice_id: int,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    inv = repository.get_invoice_by_id(db, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail=f"Invoice {invoice_id} not found.")
    if inv.pdf_path.startswith("seeded://"):
        raise HTTPException(status_code=404, detail="Seeded synthetic record has no binary PDF.")

    resolved = Path(inv.pdf_path).resolve()
    allowed_roots = [settings.upload_dir.resolve(), SAMPLE_INVOICES_DIR]
    if not any(resolved.is_relative_to(root) for root in allowed_roots) or not resolved.is_file():
        posix_leaf = inv.pdf_path.replace("\\", "/").rsplit("/", 1)[-1]
        sample_candidate = (SAMPLE_INVOICES_DIR / posix_leaf).resolve()
        if sample_candidate.is_relative_to(SAMPLE_INVOICES_DIR) and sample_candidate.is_file():
            resolved = sample_candidate
        else:
            raise HTTPException(status_code=404, detail="Invoice document file not accessible on disk.")

    media_map = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }
    media_type = media_map.get(resolved.suffix.lower(), "application/octet-stream")
    return FileResponse(path=str(resolved), media_type=media_type, filename=resolved.name)


@router.get("/api/approvals/pending", response_model=list[PendingApprovalOut])
def list_pending_approvals(
    db: Session = Depends(get_db),
) -> list[PendingApprovalOut]:
    pending_rows = db.scalars(
        select(PendingFeedbackRecord).order_by(PendingFeedbackRecord.created_at.desc())
    ).all()

    results: list[PendingApprovalOut] = []
    for row in pending_rows:
        ctx = row.context_json or {}
        inv = (
            db.scalar(
                select(Invoice)
                .options(selectinload(Invoice.findings))
                .where(Invoice.flow_id == row.flow_uuid)
            )
        )
        method_output = ctx.get("method_output") if isinstance(ctx.get("method_output"), dict) else {}
        results.append(
            PendingApprovalOut(
                flow_id=row.flow_uuid,
                method_name=str(ctx.get("method_name", "request_controller_review")),
                invoice_id=inv.id if inv else method_output.get("invoice_id"),
                invoice_number=inv.invoice_number if inv else str(method_output.get("invoice_number", "")),
                vendor_code=inv.vendor_code if inv else str(method_output.get("vendor_code", "")),
                po_number=inv.po_number if inv else str(method_output.get("po_number", "")),
                total_cents=inv.total_cents if inv else int(method_output.get("total_cents", 0)),
                leakage_cents=inv.leakage_cents if inv else int(method_output.get("leakage_cents", 0)),
                status=inv.status if inv else "awaiting_controller",
                prompt_message=str(ctx.get("message", "Controller decision required.")),
                emit_options=list(ctx.get("emit") or ["approved", "disputed", "rejected"]),
                findings=[_serialize_finding(f) for f in inv.findings] if inv else [],
                executive_summary=str(method_output.get("executive_summary", "")),
                created_at=row.created_at,
            )
        )
    return results


@router.post("/api/approvals/{flow_id}/decide", response_model=InvoiceDetailOut)
async def submit_controller_decision(
    flow_id: str,
    body: DecisionRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> InvoiceDetailOut:
    persistence = get_default_persistence(settings)
    pending = persistence.load_pending_feedback(flow_id)
    if pending is None:
        raise HTTPException(
            status_code=404,
            detail=f"No pending approval checkpoint found for flow_id '{flow_id}'.",
        )

    flow = P2PComplianceFlow.from_pending(
        flow_id,
        persistence,
        app_settings=settings,
    )
    flow.install_persistence(persistence)
    if body.reviewer_note.strip():
        flow.state.reviewer_note = body.reviewer_note.strip()

    logger.info(
        "API controller decision received flow_id=%s decision=%s note_len=%d",
        flow_id,
        body.decision,
        len(body.reviewer_note.strip()),
    )
    await flow.resume_async(body.decision)
    persistence.clear_pending_feedback(flow_id)

    db.expire_all()
    inv = repository.get_invoice_by_flow_id(db, flow_id)
    if inv is None:
        raise HTTPException(
            status_code=404,
            detail=f"Resumed flow '{flow_id}' has no invoice record in database.",
        )
    logger.info(
        "API controller resume complete flow_id=%s invoice=%s status=%s",
        inv.flow_id,
        inv.invoice_number,
        inv.status,
    )
    return _serialize_invoice_detail(db, inv)


@router.get("/api/vendors", response_model=list[VendorOut])
def list_vendors_endpoint(db: Session = Depends(get_db)) -> list[VendorOut]:
    vendors = repository.list_vendors_with_contracts(db)
    out: list[VendorOut] = []
    for v in vendors:
        contract = v.get("contract")
        contracts_out = (
            [
                ContractOut(
                    id=int(v["id"]),
                    contract_number=str(contract["contract_number"]),
                    effective_from=str(contract["effective_from"]),
                    effective_to=str(contract["effective_to"]),
                    early_pay_discount_bps=int(contract["early_pay_discount_bps"]),
                    early_pay_days=int(contract["early_pay_days"]),
                    discount_tiers_json=list(contract.get("discount_tiers") or []),
                    surcharge_rules_json=dict(contract.get("surcharge_rules") or {}),
                )
            ]
            if contract
            else []
        )
        out.append(
            VendorOut(
                id=int(v["id"]),
                vendor_code=str(v["vendor_code"]),
                name=str(v["name"]),
                tax_id=str(v["tax_id"]),
                status=str(v["status"]),
                payment_terms=str(v["payment_terms"]),
                ytd_spend_cents=int(v["ytd_spend_cents"]),
                contracts=contracts_out,
            )
        )
    return out


@router.get("/api/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs_endpoint(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[AuditLogOut]:
    rows = db.scalars(
        select(AuditLog).order_by(desc(AuditLog.created_at), desc(AuditLog.id)).limit(limit)
    ).all()
    return [_serialize_audit_log(r) for r in rows]
