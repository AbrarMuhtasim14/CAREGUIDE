"""Deterministic Task 3 financial & structural data validation engine."""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from p2p_flow.db import repository
from p2p_flow.db.models import DocumentRecord
from p2p_flow.doc_intel.schemas import ExtractedDocumentData, ValidationIssue

REQUIRED_FIELDS: tuple[str, ...] = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "currency",
    "total",
)


def _to_cents(value: float | int | str | Decimal | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    try:
        dec = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return int(dec * 100)
    except (InvalidOperation, ValueError):
        return None


def _fmt_qty(val: Decimal) -> str:
    if val == val.to_integral_value():
        return str(int(val))
    return f"{val.normalize():f}".rstrip("0").rstrip(".")


def _norm_str(val: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (val or "").lower()).strip()


def validate_document_data(
    extracted: ExtractedDocumentData,
    *,
    db: Session | None = None,
    current_doc_id: int | None = None,
    file_sha256: str | None = None,
    quality_warnings: list[str] | None = None,
) -> tuple[list[ValidationIssue], bool]:
    """Validate required fields, numeric integrity, line/subtotal/tax/total math, and duplicates.

    Returns ``(issues, needs_review)``.
    """
    issues: list[ValidationIssue] = []

    # 1. Missing required fields
    for field_name in REQUIRED_FIELDS:
        val = getattr(extracted, field_name)
        is_missing = val is None or (isinstance(val, str) and not val.strip())
        if is_missing:
            issues.append(
                ValidationIssue(
                    code="missing_field",
                    severity="error",
                    field=field_name,
                    message=f"Required field '{field_name}' is missing or could not be extracted.",
                )
            )

    # 2. Uncertain fields flagged by extractor or low image quality
    for field_name in extracted.uncertain_fields:
        issues.append(
            ValidationIssue(
                code="uncertain_field",
                severity="warning",
                field=field_name,
                message=f"Extractor marked '{field_name}' as low-confidence or ambiguous.",
            )
        )
    for warn in quality_warnings or []:
        if warn in ("low_resolution_image", "low_contrast_image", "extreme_brightness_exposure"):
            issues.append(
                ValidationIssue(
                    code="poor_image_quality",
                    severity="warning",
                    field="document",
                    message=f"Image quality warning detected ({warn}); verify OCR values carefully.",
                )
            )

    # 3. Date format validation when present
    if extracted.invoice_date:
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", extracted.invoice_date.strip()):
            issues.append(
                ValidationIssue(
                    code="invalid_date_format",
                    severity="warning",
                    field="invoice_date",
                    message=f"Invoice date '{extracted.invoice_date}' is not normalized YYYY-MM-DD.",
                    actual_value=extracted.invoice_date,
                )
            )

    # 4. Numeric sanity & negative check
    subtotal_cents = _to_cents(extracted.subtotal)
    tax_cents = _to_cents(extracted.tax)
    shipping_cents = _to_cents(extracted.shipping)
    discount_cents = _to_cents(extracted.discount)
    total_cents = _to_cents(extracted.total)

    for fname, raw_val, cents_val in (
        ("subtotal", extracted.subtotal, subtotal_cents),
        ("tax", extracted.tax, tax_cents),
        ("shipping", extracted.shipping, shipping_cents),
        ("discount", extracted.discount, discount_cents),
        ("total", extracted.total, total_cents),
    ):
        if raw_val is not None and cents_val is None:
            issues.append(
                ValidationIssue(
                    code="invalid_numeric_value",
                    severity="error",
                    field=fname,
                    message=f"Field '{fname}' has non-finite or invalid numeric value.",
                    actual_value=str(raw_val),
                )
            )
        elif cents_val is not None and cents_val < 0:
            issues.append(
                ValidationIssue(
                    code="negative_amount",
                    severity="error",
                    field=fname,
                    message=f"Field '{fname}' cannot be negative (${cents_val / 100:,.2f}).",
                    actual_value=f"{cents_val / 100:.2f}",
                    amount_impact_cents=abs(cents_val),
                )
            )

    # 5. Line-item math consistency
    computed_lines_cents = 0
    has_line_totals = False
    for idx, item in enumerate(extracted.line_items, start=1):
        lt_cents = _to_cents(item.line_total)
        qty_dec: Decimal | None = None
        if item.quantity is not None:
            try:
                qty_dec = Decimal(str(item.quantity))
            except (InvalidOperation, ValueError):
                qty_dec = None

        unit_cents = _to_cents(item.unit_price)
        if item.quantity is not None and qty_dec is not None and qty_dec < 0:
            issues.append(
                ValidationIssue(
                    code="invalid_numeric_value",
                    severity="error",
                    field=f"line_items[{idx - 1}].quantity",
                    message=f"Line {idx} ({item.description}) has negative quantity ({item.quantity}).",
                    actual_value=str(item.quantity),
                )
            )

        if qty_dec is not None and unit_cents is not None and lt_cents is not None:
            expected_lt = int((qty_dec * Decimal(unit_cents)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            diff = abs(lt_cents - expected_lt)
            if diff > 2:
                issues.append(
                    ValidationIssue(
                        code="line_item_math_mismatch",
                        severity="error",
                        field=f"line_items[{idx - 1}].line_total",
                        message=(
                            f"Line {idx} ({item.description}) qty * unit_price = "
                            f"${expected_lt / 100:,.2f}, printed ${lt_cents / 100:,.2f}."
                        ),
                        expected_value=f"{expected_lt / 100:.2f}",
                        actual_value=f"{lt_cents / 100:.2f}",
                        amount_impact_cents=diff,
                    )
                )

        if lt_cents is not None:
            computed_lines_cents += lt_cents
            has_line_totals = True

    if has_line_totals and subtotal_cents is not None:
        sub_diff = abs(subtotal_cents - computed_lines_cents)
        if sub_diff > 2:
            issues.append(
                ValidationIssue(
                    code="subtotal_mismatch",
                    severity="error",
                    field="subtotal",
                    message=(
                        f"Sum of line items (${computed_lines_cents / 100:,.2f}) does not match "
                        f"printed subtotal (${subtotal_cents / 100:,.2f})."
                    ),
                    expected_value=f"{computed_lines_cents / 100:.2f}",
                    actual_value=f"{subtotal_cents / 100:.2f}",
                    amount_impact_cents=sub_diff,
                )
            )

    # 6. Subtotal + Tax + Shipping - Discount == Total check
    if subtotal_cents is not None and total_cents is not None:
        effective_tax = tax_cents if tax_cents is not None else 0
        effective_shipping = shipping_cents if shipping_cents is not None else 0
        effective_discount = discount_cents if discount_cents is not None else 0
        expected_total = subtotal_cents + effective_tax + effective_shipping - effective_discount
        tot_diff = abs(total_cents - expected_total)
        if tot_diff > 2:
            extras = ""
            if effective_shipping:
                extras += f" + Shipping (${effective_shipping / 100:,.2f})"
            if effective_discount:
                extras += f" - Discount (${effective_discount / 100:,.2f})"
            issues.append(
                ValidationIssue(
                    code="total_math_mismatch",
                    severity="error",
                    field="total",
                    message=(
                        f"Subtotal (${subtotal_cents / 100:,.2f}) + Tax (${effective_tax / 100:,.2f}){extras} = "
                        f"${expected_total / 100:,.2f}, printed total is ${total_cents / 100:,.2f}."
                    ),
                    expected_value=f"{expected_total / 100:.2f}",
                    actual_value=f"{total_cents / 100:.2f}",
                    amount_impact_cents=tot_diff,
                )
            )

    # 7. Duplicate invoice detection against DB
    if db is not None:
        if extracted.invoice_number:
            stmt = select(DocumentRecord).where(
                DocumentRecord.invoice_number == extracted.invoice_number.strip()
            )
            if current_doc_id is not None:
                stmt = stmt.where(DocumentRecord.id != current_doc_id)
            candidates = list(db.scalars(stmt).all())
            target_sup = _norm_str(extracted.supplier_name)
            for cand in candidates:
                cand_sup = _norm_str(cand.supplier_name)
                if not target_sup or not cand_sup or target_sup == cand_sup:
                    issues.append(
                        ValidationIssue(
                            code="duplicate_invoice",
                            severity="critical",
                            field="invoice_number",
                            message=(
                                f"Duplicate invoice '{extracted.invoice_number}' already exists "
                                f"(Document #{cand.id}: {cand.filename})."
                            ),
                            actual_value=extracted.invoice_number,
                            amount_impact_cents=total_cents or 0,
                        )
                    )
                    break

        if file_sha256:
            sha_stmt = select(DocumentRecord).where(DocumentRecord.sha256 == file_sha256)
            if current_doc_id is not None:
                sha_stmt = sha_stmt.where(DocumentRecord.id != current_doc_id)
            dup_file = db.scalars(sha_stmt).first()
            if dup_file is not None and not any(i.code == "duplicate_invoice" for i in issues):
                issues.append(
                    ValidationIssue(
                        code="duplicate_file_hash",
                        severity="warning",
                        field="sha256",
                        message=f"Identical file SHA-256 already uploaded as Document #{dup_file.id} ({dup_file.filename}).",
                    )
                )

        # 8. Optional 3-way PO & Goods Receipt check when PO number matches Neon records
        if extracted.po_number:
            po = repository.get_po_by_number(db, extracted.po_number.strip())
            if po is not None:
                po_items = {
                    str(it.get("sku", "")).strip().upper(): it
                    for it in (po.line_items_json or [])
                    if it.get("sku")
                }
                rec_qty: dict[str, Decimal] = {}
                for rec in repository.get_receipts_for_po(db, po.id):
                    for r_it in rec.received_items_json or []:
                        sku_k = str(r_it.get("sku", "")).strip().upper()
                        if sku_k:
                            rec_qty[sku_k] = rec_qty.get(sku_k, Decimal("0")) + Decimal(
                                str(r_it.get("received_qty", 0))
                            )

                for idx, item in enumerate(extracted.line_items):
                    if item.quantity is None:
                        continue
                    inv_qty = Decimal(str(item.quantity))
                    sku_key = (item.sku or "").strip().upper()
                    if not sku_key and len(po_items) == 1 and len(extracted.line_items) == 1:
                        sku_key = next(iter(po_items))
                    if sku_key not in po_items:
                        continue

                    po_row = po_items[sku_key]
                    ordered_qty = Decimal(str(po_row.get("quantity", 0)))
                    received_qty = rec_qty.get(sku_key, Decimal("0"))
                    unit_c = _to_cents(item.unit_price) or int(po_row.get("unit_price_cents", 0))

                    if inv_qty > received_qty:
                        excess = inv_qty - received_qty
                        impact = int((excess * Decimal(unit_c)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                        inv_str = _fmt_qty(inv_qty)
                        rec_str = _fmt_qty(received_qty)
                        exc_str = _fmt_qty(excess)
                        issues.append(
                            ValidationIssue(
                                code="unreceived_goods_overcharge",
                                severity="critical",
                                field=f"line_items[{idx}].quantity",
                                message=(
                                    f"PO {po.po_number} ({sku_key}): billed {inv_str} unit(s), "
                                    f"but warehouse Goods Receipt only logged {rec_str} unit(s) received "
                                    f"({exc_str} unreceived unit(s) overbilled = ${impact / 100:,.2f})."
                                ),
                                expected_value=rec_str,
                                actual_value=inv_str,
                                amount_impact_cents=impact,
                            )
                        )
                    elif inv_qty > ordered_qty:
                        excess = inv_qty - ordered_qty
                        impact = int((excess * Decimal(unit_c)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                        inv_str = _fmt_qty(inv_qty)
                        ord_str = _fmt_qty(ordered_qty)
                        issues.append(
                            ValidationIssue(
                                code="po_overbilled_qty",
                                severity="error",
                                field=f"line_items[{idx}].quantity",
                                message=(
                                    f"PO {po.po_number} ({sku_key}): billed {inv_str} vs PO ordered {ord_str}."
                                ),
                                expected_value=ord_str,
                                actual_value=inv_str,
                                amount_impact_cents=impact,
                            )
                        )

    needs_review = any(i.severity in ("warning", "error", "critical") for i in issues)
    return issues, needs_review
