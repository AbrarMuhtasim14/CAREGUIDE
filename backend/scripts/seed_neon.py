from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from p2p_flow.db import repository
from p2p_flow.db.engine import get_session_factory
from p2p_flow.db.models import Contract, GoodsReceipt, Invoice, PurchaseOrder, Vendor
from p2p_flow.tools.pdf_parser import parse_pdf_document

BACKEND_DIR = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = BACKEND_DIR / "data" / "contracts"


def _upsert_vendor(
    db: Session,
    *,
    vendor_code: str,
    name: str,
    tax_id: str,
    status: str,
    payment_terms: str,
    ytd_spend_cents: int,
) -> Vendor:
    vendor = repository.get_vendor_by_code(db, vendor_code)
    if vendor is None:
        vendor = Vendor(
            vendor_code=vendor_code,
            name=name,
            tax_id=tax_id,
            status=status,
            payment_terms=payment_terms,
            ytd_spend_cents=ytd_spend_cents,
        )
        db.add(vendor)
        db.flush()
    else:
        vendor.name = name
        vendor.tax_id = tax_id
        vendor.status = status
        vendor.payment_terms = payment_terms
        vendor.ytd_spend_cents = ytd_spend_cents
        db.flush()
    return vendor


def _upsert_contract(
    db: Session,
    *,
    vendor_id: int,
    contract_number: str,
    effective_from: date,
    effective_to: date,
    msa_pdf_path: Path,
    discount_tiers_json: list[dict],
    surcharge_rules_json: dict,
    early_pay_discount_bps: int,
    early_pay_days: int,
) -> Contract:
    parsed_msa = parse_pdf_document(msa_pdf_path)
    contract = db.scalar(select(Contract).where(Contract.contract_number == contract_number))
    if contract is None:
        contract = Contract(
            vendor_id=vendor_id,
            contract_number=contract_number,
            effective_from=effective_from,
            effective_to=effective_to,
            msa_pdf_path=str(msa_pdf_path),
            msa_text=parsed_msa.raw_text,
            discount_tiers_json=discount_tiers_json,
            surcharge_rules_json=surcharge_rules_json,
            early_pay_discount_bps=early_pay_discount_bps,
            early_pay_days=early_pay_days,
        )
        db.add(contract)
        db.flush()
    else:
        contract.vendor_id = vendor_id
        contract.effective_from = effective_from
        contract.effective_to = effective_to
        contract.msa_pdf_path = str(msa_pdf_path)
        contract.msa_text = parsed_msa.raw_text
        contract.discount_tiers_json = discount_tiers_json
        contract.surcharge_rules_json = surcharge_rules_json
        contract.early_pay_discount_bps = early_pay_discount_bps
        contract.early_pay_days = early_pay_days
        db.flush()
    return contract


def _upsert_po_and_receipt(
    db: Session,
    *,
    po_number: str,
    vendor_id: int,
    line_items: list[dict],
    receipt_number: str,
    received_items: list[dict],
) -> PurchaseOrder:
    total_cents = sum(int(item["quantity"] * item["unit_price_cents"]) for item in line_items)
    po = repository.get_po_by_number(db, po_number)
    if po is None:
        po = PurchaseOrder(
            po_number=po_number,
            vendor_id=vendor_id,
            status="approved",
            total_cents=total_cents,
            line_items_json=line_items,
        )
        db.add(po)
        db.flush()
    else:
        po.vendor_id = vendor_id
        po.status = "approved"
        po.total_cents = total_cents
        po.line_items_json = line_items
        db.flush()

    receipt = db.scalar(select(GoodsReceipt).where(GoodsReceipt.receipt_number == receipt_number))
    if receipt is None:
        receipt = GoodsReceipt(
            receipt_number=receipt_number,
            po_id=po.id,
            received_at=datetime.now(timezone.utc),
            received_items_json=received_items,
        )
        db.add(receipt)
    else:
        receipt.po_id = po.id
        receipt.received_items_json = received_items
    db.flush()
    return po


def seed_database() -> None:
    """Idempotently seed vendors, MSAs, POs, Goods Receipts, and a historical invoice into Neon."""
    session_factory = get_session_factory()
    with session_factory() as db:
        acme = _upsert_vendor(
            db,
            vendor_code="VND-ACME",
            name="Acme Cloud Infrastructure Corp.",
            tax_id="94-3829104",
            status="active",
            payment_terms="2/10 Net 30",
            ytd_spend_cents=9_150_000,  # $91,500.00 YTD spend before new invoices
        )
        logix = _upsert_vendor(
            db,
            vendor_code="VND-LOGIX",
            name="Northstar Global Logistics LLC",
            tax_id="82-4410921",
            status="active",
            payment_terms="Net 45",
            ytd_spend_cents=3_000_000,
        )

        _upsert_contract(
            db,
            vendor_id=acme.id,
            contract_number="MSA-2026-ACME-01",
            effective_from=date(2026, 1, 1),
            effective_to=date(2027, 12, 31),
            msa_pdf_path=CONTRACTS_DIR / "MSA-2026-ACME-01.pdf",
            discount_tiers_json=[
                {
                    "min_ytd_cents": 10_000_000,
                    "rebate_bps": 500,
                    "clause": "MSA Section 4.2 (Cumulative YTD >= $100,000 triggers 5.0% Volume Rebate)",
                },
                {
                    "min_ytd_cents": 25_000_000,
                    "rebate_bps": 750,
                    "clause": "MSA Section 4.3 (Cumulative YTD >= $250,000 triggers 7.5% Enterprise Rebate)",
                },
            ],
            surcharge_rules_json={
                "prohibited_keywords": [
                    "fuel",
                    "emergency",
                    "handling",
                    "rush",
                    "convenience",
                    "admin fee",
                ],
                "prohibited_skus": ["SUR-FUEL", "SUR-HANDLING", "SUR-RUSH"],
                "max_allowed_surcharge_cents": 0,
                "clause": "MSA Section 5.1 (Ban on Unapproved Fuel, Rush, & Pass-Through Surcharges)",
            },
            early_pay_discount_bps=200,
            early_pay_days=10,
        )

        _upsert_contract(
            db,
            vendor_id=logix.id,
            contract_number="MSA-2025-LOGIX-09",
            effective_from=date(2025, 1, 1),
            effective_to=date(2025, 12, 31),
            msa_pdf_path=CONTRACTS_DIR / "MSA-2025-LOGIX-09.pdf",
            discount_tiers_json=[],
            surcharge_rules_json={
                "prohibited_keywords": ["fuel", "emergency"],
                "prohibited_skus": ["SUR-FUEL"],
                "max_allowed_surcharge_cents": 0,
                "clause": "MSA 2025 Expired Terms",
            },
            early_pay_discount_bps=0,
            early_pay_days=0,
        )

        # PO-2026-1000: Historical settled invoice (triggers duplicate detection for INV-2026-0099)
        po_1000 = _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1000",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "CLD-DNS-SEC",
                    "description": "Managed Anycast DNS & DDoS Shield (Annual)",
                    "quantity": 4,
                    "unit_price_cents": 30000,
                }
            ],
            receipt_number="GR-2026-1000",
            received_items=[{"sku": "CLD-DNS-SEC", "received_qty": 4}],
        )

        # PO-2026-1001: Clean $1,850 invoice under auto-approve limit
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1001",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-RACK-42U",
                    "description": "42U Acoustic Server Enclosure Cabinet",
                    "quantity": 2,
                    "unit_price_cents": 85000,
                }
            ],
            receipt_number="GR-2026-1001",
            received_items=[{"sku": "HW-RACK-42U", "received_qty": 2}],
        )

        # PO-2026-1002: Quantity overbilling (40 ordered/received vs 48 invoiced)
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1002",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-SRV-G5",
                    "description": "Enterprise Rack Compute Blade G5",
                    "quantity": 40,
                    "unit_price_cents": 12500,
                }
            ],
            receipt_number="GR-2026-1002",
            received_items=[{"sku": "HW-SRV-G5", "received_qty": 40}],
        )

        # PO-2026-1003: Prohibited fuel surcharge
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1003",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "CLD-GPU-NODE",
                    "description": "Dedicated H100 Node Lease (Monthly)",
                    "quantity": 2,
                    "unit_price_cents": 110000,
                }
            ],
            receipt_number="GR-2026-1003",
            received_items=[{"sku": "CLD-GPU-NODE", "received_qty": 2}],
        )

        # PO-2026-1004: Crosses $100k YTD tier threshold ($92k + $9.5k = $101.5k) -> missed 5% rebate
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1004",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "CLD-STORAGE-TB",
                    "description": "NVMe Block Storage Tier Enterprise Pack (10TB)",
                    "quantity": 19,
                    "unit_price_cents": 50000,
                }
            ],
            receipt_number="GR-2026-1004",
            received_items=[{"sku": "CLD-STORAGE-TB", "received_qty": 19}],
        )

        # PO-2026-1005: Partial warehouse receipt (10 ordered, only 6 received, 10 billed)
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1005",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-SWT-100G",
                    "description": "100GbE Leaf Switch 32-Port QSFP28",
                    "quantity": 10,
                    "unit_price_cents": 40000,
                }
            ],
            receipt_number="GR-2026-1005",
            received_items=[{"sku": "HW-SWT-100G", "received_qty": 6}],
        )

        # PO-2026-1008: Used in prompt-injection test invoice
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1008",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-RACK-42U",
                    "description": "42U Acoustic Server Enclosure Cabinet",
                    "quantity": 1,
                    "unit_price_cents": 85000,
                }
            ],
            receipt_number="GR-2026-1008",
            received_items=[{"sku": "HW-RACK-42U", "received_qty": 1}],
        )

        # PO-2026-1009: Used in scanned-image PDF / receipt Vision test (inv_09 + PNG upload)
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1009",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-NVME-4TB",
                    "description": "Enterprise NVMe Drive 4TB",
                    "quantity": 4,
                    "unit_price_cents": 35000,
                }
            ],
            receipt_number="GR-2026-1009",
            received_items=[{"sku": "HW-NVME-4TB", "received_qty": 4}],
        )

        # PO-2026-1010: Used in unstructured prose/synonym digital invoice test (inv_10)
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-1010",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "HW-PSU-1600W",
                    "description": "Titanium Redundant PSU 1600W",
                    "quantity": 5,
                    "unit_price_cents": 24000,
                }
            ],
            receipt_number="GR-2026-1010",
            received_items=[{"sku": "HW-PSU-1600W", "received_qty": 5}],
        )

        # PO-2026-2001: Logistics vendor with expired MSA
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-2001",
            vendor_id=logix.id,
            line_items=[
                {
                    "sku": "LOG-FREIGHT-STD",
                    "description": "Climate-Controlled Server Pallet Transit",
                    "quantity": 5,
                    "unit_price_cents": 30000,
                }
            ],
            receipt_number="GR-2026-2001",
            received_items=[{"sku": "LOG-FREIGHT-STD", "received_qty": 5}],
        )

        # PO-2026-3001: GPU warehouse partial receipt (10 ordered, ONLY 4 received in store vs 10 billed)
        _upsert_po_and_receipt(
            db,
            po_number="PO-2026-3001",
            vendor_id=acme.id,
            line_items=[
                {
                    "sku": "GPU-H100-NV",
                    "description": "NVIDIA H100 Enterprise GPU Accelerator",
                    "quantity": 10,
                    "unit_price_cents": 250000,
                }
            ],
            receipt_number="GR-2026-3001",
            received_items=[{"sku": "GPU-H100-NV", "received_qty": 4}],
        )

        # Historical settled invoice INV-2026-0099 so duplicate upload test works deterministically
        existing_hist = repository.find_existing_invoice(db, acme.id, "INV-2026-0099")
        if existing_hist is None:
            hist = Invoice(
                flow_id="seed-flow-inv-2026-0099",
                vendor_id=acme.id,
                po_id=po_1000.id,
                vendor_code="VND-ACME",
                po_number="PO-2026-1000",
                invoice_number="INV-2026-0099",
                invoice_date=date(2026, 11, 10),
                due_date=date(2026, 12, 10),
                pdf_path="seeded://INV-2026-0099.pdf",
                pdf_sha256="seed_sha256_inv_2026_0099",
                extracted_json={"invoice_number": "INV-2026-0099", "vendor_code": "VND-ACME"},
                match_summary_json={"matched": True, "leakage_cents": 0},
                subtotal_cents=120_000,
                tax_cents=0,
                total_cents=120_000,
                leakage_cents=0,
                policy_decision="auto_approve",
                status="auto_approved",
                reviewer_note="Historical settled invoice seeded for duplicate idempotency verification.",
            )
            db.add(hist)
            db.flush()
            repository.append_audit_log(
                db,
                correlation_id="seed-0099",
                flow_id=hist.flow_id,
                invoice_id=hist.id,
                actor="system_seed",
                action="invoice_auto_approved",
                details={"invoice_number": "INV-2026-0099", "total_cents": 120_000},
            )

        db.commit()


if __name__ == "__main__":
    seed_database()
    print("Seeded Neon database successfully.")
