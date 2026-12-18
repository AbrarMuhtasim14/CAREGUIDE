"""Repository functions for P2P domain operations with explicit column projections."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from p2p_flow.db.models import (
    AuditLog,
    ComplianceFinding,
    Contract,
    GoodsReceipt,
    Invoice,
    PurchaseOrder,
    Vendor,
)


def compute_payload_sha256(payload: Any) -> str:
    """Return deterministic SHA-256 hex digest of a JSON-serializable object."""
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_vendor_by_code(db: Session, vendor_code: str) -> Vendor | None:
    return db.execute(select(Vendor).where(Vendor.vendor_code == vendor_code)).scalar_one_or_none()


def get_active_contract(db: Session, vendor_id: int, as_of_date: date) -> Contract | None:
    stmt = (
        select(Contract)
        .where(
            Contract.vendor_id == vendor_id,
            Contract.effective_from <= as_of_date,
            Contract.effective_to >= as_of_date,
        )
        .order_by(desc(Contract.effective_to))
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def get_latest_contract_for_vendor(db: Session, vendor_id: int) -> Contract | None:
    stmt = (
        select(Contract)
        .where(Contract.vendor_id == vendor_id)
        .order_by(desc(Contract.effective_to))
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def get_po_by_number(db: Session, po_number: str) -> PurchaseOrder | None:
    return db.execute(
        select(PurchaseOrder).where(PurchaseOrder.po_number == po_number)
    ).scalar_one_or_none()


def get_receipts_for_po(db: Session, po_id: int) -> list[GoodsReceipt]:
    return list(
        db.execute(
            select(GoodsReceipt).where(GoodsReceipt.po_id == po_id).order_by(GoodsReceipt.received_at.asc())
        ).scalars()
    )


def find_existing_invoice(db: Session, vendor_id: int, invoice_number: str) -> Invoice | None:
    return db.execute(
        select(Invoice).where(
            Invoice.vendor_id == vendor_id,
            Invoice.invoice_number == invoice_number,
        )
    ).scalar_one_or_none()


def get_invoice_by_flow_id(db: Session, flow_id: str) -> Invoice | None:
    return db.execute(select(Invoice).where(Invoice.flow_id == flow_id)).scalar_one_or_none()


def get_invoice_by_id(db: Session, invoice_id: int) -> Invoice | None:
    return db.execute(select(Invoice).where(Invoice.id == invoice_id)).scalar_one_or_none()


def list_invoices(db: Session, *, status: str | None = None, limit: int = 50, offset: int = 0) -> list[Invoice]:
    stmt = select(Invoice).order_by(desc(Invoice.created_at)).limit(limit).offset(offset)
    if status:
        stmt = stmt.where(Invoice.status == status)
    return list(db.execute(stmt).scalars())


def list_vendors_with_contracts(db: Session) -> list[dict[str, Any]]:
    vendors = list(db.execute(select(Vendor).order_by(Vendor.vendor_code.asc())).scalars())
    results: list[dict[str, Any]] = []
    for vendor in vendors:
        contract = get_latest_contract_for_vendor(db, vendor.id)
        results.append(
            {
                "id": vendor.id,
                "vendor_code": vendor.vendor_code,
                "name": vendor.name,
                "tax_id": vendor.tax_id,
                "status": vendor.status,
                "payment_terms": vendor.payment_terms,
                "ytd_spend_cents": vendor.ytd_spend_cents,
                "contract": {
                    "contract_number": contract.contract_number,
                    "effective_from": contract.effective_from.isoformat(),
                    "effective_to": contract.effective_to.isoformat(),
                    "discount_tiers": contract.discount_tiers_json,
                    "surcharge_rules": contract.surcharge_rules_json,
                    "early_pay_discount_bps": contract.early_pay_discount_bps,
                    "early_pay_days": contract.early_pay_days,
                }
                if contract
                else None,
            }
        )
    return results


def append_audit_log(
    db: Session,
    *,
    correlation_id: str,
    flow_id: str,
    invoice_id: int | None,
    actor: str,
    action: str,
    details: dict[str, Any],
) -> AuditLog:
    entry = AuditLog(
        correlation_id=correlation_id,
        flow_id=flow_id,
        invoice_id=invoice_id,
        actor=actor,
        action=action,
        payload_sha256=compute_payload_sha256(details),
        details_json=details,
    )
    db.add(entry)
    return entry


def replace_invoice_findings(
    db: Session,
    *,
    invoice_id: int,
    findings: list[dict[str, Any]],
) -> None:
    existing = list(
        db.execute(select(ComplianceFinding).where(ComplianceFinding.invoice_id == invoice_id)).scalars()
    )
    for row in existing:
        db.delete(row)
    db.flush()
    for item in findings:
        db.add(
            ComplianceFinding(
                invoice_id=invoice_id,
                finding_type=item["finding_type"],
                severity=item.get("severity", "MEDIUM"),
                amount_impact_cents=int(item.get("amount_impact_cents", 0)),
                clause_citation=item.get("clause_citation", ""),
                explanation=item.get("explanation", ""),
            )
        )
