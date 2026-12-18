"""Deterministic PDF-to-PDF and PDF-to-Excel/CSV cross-verification engine."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from p2p_flow.db.models import DocumentRecord
from p2p_flow.doc_intel.schemas import CrossVerificationFieldDiff, CrossVerificationSummary


def _norm(val: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(val or "").lower()).strip()


def _to_cents(val: Any) -> int | None:
    if val is None:
        return None
    cleaned = re.sub(r"[^0-9.-]", "", str(val))
    if not cleaned or cleaned in ("-", "."):
        return None
    try:
        dec = Decimal(cleaned).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return int(dec * 100)
    except (InvalidOperation, ValueError):
        return None


def _pick_row_value(row: dict[str, Any], aliases: tuple[str, ...]) -> Any:
    norm_map = {re.sub(r"[^a-z0-9]+", "_", k.lower()).strip("_"): v for k, v in row.items()}
    for alias in aliases:
        if alias in norm_map and norm_map[alias] is not None:
            return norm_map[alias]
    for k, v in norm_map.items():
        if v is not None and any(alias in k for alias in aliases):
            return v
    return None


def _compare_pair(
    source_label: str,
    src: dict[str, Any],
    tgt: dict[str, Any],
) -> tuple[list[CrossVerificationFieldDiff], int]:
    diffs: list[CrossVerificationFieldDiff] = []
    total_variance_cents = 0

    for field in ("invoice_number", "invoice_date", "supplier_name", "customer_name", "currency"):
        s_val = src.get(field)
        t_val = tgt.get(field)
        matched = _norm(s_val) == _norm(t_val) and bool(_norm(s_val) or _norm(t_val))
        if s_val is None and t_val is None:
            matched = True
        diffs.append(
            CrossVerificationFieldDiff(
                field=field,
                source_value=s_val,
                target_value=t_val,
                matched=matched,
                note="" if matched else f"{source_label} '{s_val}' != target '{t_val}'",
            )
        )

    for field in ("subtotal", "tax", "total"):
        s_cents = _to_cents(src.get(field))
        t_cents = _to_cents(tgt.get(field))
        if s_cents is None and t_cents is None:
            matched = True
            variance = 0
        elif s_cents is None or t_cents is None:
            matched = False
            variance = abs((s_cents or 0) - (t_cents or 0))
        else:
            variance = abs(s_cents - t_cents)
            matched = variance <= 2

        if field == "total":
            total_variance_cents = variance
        elif not matched and total_variance_cents == 0:
            total_variance_cents = max(total_variance_cents, variance)

        diffs.append(
            CrossVerificationFieldDiff(
                field=field,
                source_value=None if s_cents is None else round(s_cents / 100.0, 2),
                target_value=None if t_cents is None else round(t_cents / 100.0, 2),
                matched=matched,
                note="" if matched else f"Variance of ${variance / 100:,.2f}",
            )
        )

    return diffs, total_variance_cents


def cross_verify_documents(
    source: DocumentRecord,
    target: DocumentRecord,
) -> CrossVerificationSummary:
    """Compare source document against target PDF or Excel/CSV ledger deterministically."""
    src_ext = dict(source.extracted_json or {})
    src_dict = {
        "invoice_number": source.invoice_number or src_ext.get("invoice_number"),
        "invoice_date": source.invoice_date or src_ext.get("invoice_date"),
        "supplier_name": source.supplier_name or src_ext.get("supplier_name"),
        "customer_name": source.customer_name or src_ext.get("customer_name"),
        "currency": source.currency or src_ext.get("currency"),
        "subtotal": src_ext.get("subtotal") if src_ext.get("subtotal") is not None else (source.subtotal_cents / 100.0 if source.subtotal_cents is not None else None),
        "tax": src_ext.get("tax") if src_ext.get("tax") is not None else (source.tax_cents / 100.0 if source.tax_cents is not None else None),
        "total": src_ext.get("total") if src_ext.get("total") is not None else (source.total_cents / 100.0 if source.total_cents is not None else None),
    }

    # Mode 1: PDF <-> PDF (or Image <-> PDF)
    if target.file_kind != "spreadsheet":
        tgt_ext = dict(target.extracted_json or {})
        tgt_dict = {
            "invoice_number": target.invoice_number or tgt_ext.get("invoice_number"),
            "invoice_date": target.invoice_date or tgt_ext.get("invoice_date"),
            "supplier_name": target.supplier_name or tgt_ext.get("supplier_name"),
            "customer_name": target.customer_name or tgt_ext.get("customer_name"),
            "currency": target.currency or tgt_ext.get("currency"),
            "subtotal": tgt_ext.get("subtotal") if tgt_ext.get("subtotal") is not None else (target.subtotal_cents / 100.0 if target.subtotal_cents is not None else None),
            "tax": tgt_ext.get("tax") if tgt_ext.get("tax") is not None else (target.tax_cents / 100.0 if target.tax_cents is not None else None),
            "total": tgt_ext.get("total") if tgt_ext.get("total") is not None else (target.total_cents / 100.0 if target.total_cents is not None else None),
        }
        diffs, variance = _compare_pair("Source PDF", src_dict, tgt_dict)
        discrepancies = [d for d in diffs if not d.matched]

        line_diffs: list[dict[str, Any]] = []
        src_lines = list(src_ext.get("line_items") or [])
        tgt_lines = list(tgt_ext.get("line_items") or [])
        if src_lines or tgt_lines:
            max_len = max(len(src_lines), len(tgt_lines))
            for idx in range(max_len):
                sl = src_lines[idx] if idx < len(src_lines) else None
                tl = tgt_lines[idx] if idx < len(tgt_lines) else None
                if sl is None or tl is None:
                    line_diffs.append({"line": idx + 1, "issue": "missing_line_item", "source": sl, "target": tl})
                    continue
                s_lt = _to_cents(sl.get("line_total"))
                t_lt = _to_cents(tl.get("line_total"))
                if s_lt != t_lt or _norm(sl.get("description")) != _norm(tl.get("description")):
                    line_diffs.append(
                        {
                            "line": idx + 1,
                            "issue": "line_mismatch",
                            "source_desc": sl.get("description"),
                            "target_desc": tl.get("description"),
                            "source_total": sl.get("line_total"),
                            "target_total": tl.get("line_total"),
                        }
                    )

        total_disc = len(discrepancies) + len(line_diffs)
        return CrossVerificationSummary(
            mode="pdf_to_pdf",
            status="matched" if total_disc == 0 else "discrepancy",
            source_document_id=source.id,
            target_document_id=target.id,
            matched_key=str(src_dict.get("invoice_number") or ""),
            discrepancy_count=total_disc,
            total_variance_cents=variance,
            field_diffs=diffs,
            line_discrepancies=line_diffs,
            notes=[f"Compared {source.filename} against {target.filename}."],
        )

    # Mode 2: PDF <-> Excel/CSV
    rows = list(target.spreadsheet_rows_json or [])
    src_inv_norm = _norm(src_dict.get("invoice_number"))
    matched_row: dict[str, Any] | None = None

    for row in rows:
        row_inv = _norm(_pick_row_value(row, ("invoice_number", "invoice_no", "inv_no", "voucher_no")))
        if src_inv_norm and row_inv and src_inv_norm == row_inv:
            matched_row = row
            break

    if matched_row is None and src_dict.get("supplier_name"):
        src_sup = _norm(src_dict.get("supplier_name"))
        src_tot = _to_cents(src_dict.get("total"))
        for row in rows:
            row_sup = _norm(_pick_row_value(row, ("supplier_name", "supplier", "vendor_name", "vendor")))
            row_tot = _to_cents(_pick_row_value(row, ("total", "total_amount", "grand_total", "amount")))
            if src_sup and row_sup == src_sup and (src_tot is None or row_tot == src_tot):
                matched_row = row
                break

    if matched_row is None:
        return CrossVerificationSummary(
            mode="pdf_to_excel",
            status="missing_counterpart",
            source_document_id=source.id,
            target_document_id=target.id,
            matched_key=str(src_dict.get("invoice_number") or ""),
            discrepancy_count=1,
            total_variance_cents=_to_cents(src_dict.get("total")) or 0,
            field_diffs=[],
            line_discrepancies=[],
            notes=[
                f"No matching row found in spreadsheet '{target.filename}' "
                f"for invoice '{src_dict.get('invoice_number') or 'unknown'}' across {len(rows)} row(s)."
            ],
        )

    row_dict = {
        "invoice_number": _pick_row_value(matched_row, ("invoice_number", "invoice_no", "inv_no", "voucher_no")),
        "invoice_date": _pick_row_value(matched_row, ("invoice_date", "date", "issue_date")),
        "supplier_name": _pick_row_value(matched_row, ("supplier_name", "supplier", "vendor_name", "vendor")),
        "customer_name": _pick_row_value(matched_row, ("customer_name", "customer", "buyer", "bill_to")),
        "currency": _pick_row_value(matched_row, ("currency", "curr")),
        "subtotal": _pick_row_value(matched_row, ("subtotal", "sub_total", "net_amount")),
        "tax": _pick_row_value(matched_row, ("tax", "tax_amount", "vat")),
        "total": _pick_row_value(matched_row, ("total", "total_amount", "grand_total", "amount")),
    }
    # Normalize ISO date from Excel timestamps if needed
    if row_dict["invoice_date"] is not None:
        row_dict["invoice_date"] = str(row_dict["invoice_date"])[:10]

    diffs, variance = _compare_pair("PDF", src_dict, row_dict)
    # Ignore fields absent from spreadsheet schema when spreadsheet is a summary ledger
    active_diffs = [d for d in diffs if not (d.target_value is None and d.field in ("customer_name", "currency") and d.source_value is not None)]
    discrepancies = [d for d in active_diffs if not d.matched]

    return CrossVerificationSummary(
        mode="pdf_to_excel",
        status="matched" if not discrepancies else "discrepancy",
        source_document_id=source.id,
        target_document_id=target.id,
        matched_key=str(src_dict.get("invoice_number") or ""),
        discrepancy_count=len(discrepancies),
        total_variance_cents=variance,
        field_diffs=diffs,
        line_discrepancies=[],
        notes=[
            f"Matched sheet '{matched_row.get('_sheet', 'default')}' row against PDF '{source.filename}'."
        ],
    )
