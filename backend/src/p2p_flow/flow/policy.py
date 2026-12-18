from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from p2p_flow.db import repository
from p2p_flow.db.models import Contract, PurchaseOrder, Vendor
from p2p_flow.flow.schemas import (
    ExtractedInvoice,
    FindingItem,
    LineMatchDetail,
    PolicyEvaluation,
    ThreeWayMatchResult,
)


def dollars_to_cents(value: float | int | str | Decimal) -> int:
    """Convert a decimal currency amount into exact integer cents."""
    dec = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return int(dec * 100)


def compute_line_expected_cents(qty: float | int | str | Decimal, unit_cents: int) -> int:
    """Multiply decimal quantity by integer unit cents deterministically."""
    dec = (Decimal(str(qty)) * Decimal(unit_cents)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(dec)


def parse_iso_date(raw_date: str) -> date | None:
    """Parse YYYY-MM-DD dates safely without raising on malformed extracted text."""
    try:
        return date.fromisoformat(raw_date.strip()[:10])
    except Exception:
        return None


def compute_applicable_rebate_bps(
    discount_tiers: list[dict[str, Any]] | None,
    cumulative_ytd_cents: int,
) -> tuple[int, str]:
    """Determine the highest contract volume rebate tier triggered by cumulative YTD spend."""
    best_bps = 0
    best_clause = "MSA Volume Rebate Schedule"
    for tier in discount_tiers or []:
        min_cents = int(tier.get("min_ytd_cents", 0))
        bps = int(tier.get("rebate_bps", 0))
        if cumulative_ytd_cents >= min_cents and bps > best_bps:
            best_bps = bps
            best_clause = str(tier.get("clause", best_clause))
    return best_bps, best_clause


def _is_prohibited_surcharge(
    sku: str,
    description: str,
    category: str,
    surcharge_rules: dict[str, Any] | None,
) -> tuple[bool, str]:
    rules = surcharge_rules or {}
    clause = str(rules.get("clause", "MSA Section 5.1 (Prohibited Surcharges)"))
    prohibited_skus = {str(s).upper() for s in rules.get("prohibited_skus", [])}
    prohibited_keywords = [str(k).lower() for k in rules.get("prohibited_keywords", [])]

    norm_sku = sku.strip().upper()
    norm_desc = description.strip().lower()
    norm_cat = category.strip().lower()

    if norm_sku in prohibited_skus:
        return True, clause
    if norm_cat == "surcharge" and int(rules.get("max_allowed_surcharge_cents", 0)) == 0:
        return True, clause
    if any(kw in norm_desc for kw in prohibited_keywords):
        return True, clause
    return False, clause


def run_deterministic_three_way_match(
    db: Session,
    extracted: ExtractedInvoice,
    *,
    current_invoice_id: int | None = None,
    injection_detected: bool = False,
    injection_rules: list[str] | None = None,
) -> ThreeWayMatchResult:
    """Execute deterministic Python Decimal 3-way PO/Receipt/Contract math and rules."""
    findings: list[FindingItem] = []

    if injection_detected:
        findings.append(
            FindingItem(
                finding_type="prompt_injection_detected",
                severity="critical",
                amount_impact_cents=0,
                clause_citation="Security Policy SEC-01 (Untrusted Document Guardrail)",
                explanation=(
                    "Adversarial prompt-injection instruction patterns detected in invoice PDF text: "
                    + ", ".join(injection_rules or [])
                ),
            )
        )

    vendor: Vendor | None = repository.get_vendor_by_code(db, extracted.vendor_code.strip())
    if vendor is None and extracted.vendor_name.strip():
        target_name = re.sub(r"[^a-z0-9]+", " ", extracted.vendor_name.lower()).strip()
        for candidate in db.scalars(select(Vendor)).all():
            cand_norm = re.sub(r"[^a-z0-9]+", " ", candidate.name.lower()).strip()
            if cand_norm == target_name or (
                len(target_name) >= 6 and (target_name in cand_norm or cand_norm in target_name)
            ):
                vendor = candidate
                break
    vendor_found = vendor is not None
    vendor_active = bool(vendor and vendor.status.lower() == "active")

    if not vendor_found:
        findings.append(
            FindingItem(
                finding_type="unknown_vendor",
                severity="critical",
                amount_impact_cents=dollars_to_cents(extracted.total_amount),
                clause_citation="P2P Control POL-01 (Approved Vendor Master)",
                explanation=f"Vendor code '{extracted.vendor_code}' does not exist in Neon vendor master.",
            )
        )
    elif not vendor_active and vendor is not None:
        findings.append(
            FindingItem(
                finding_type="inactive_vendor",
                severity="critical",
                amount_impact_cents=dollars_to_cents(extracted.total_amount),
                clause_citation="P2P Control POL-01 (Active Vendor Status Required)",
                explanation=f"Vendor {vendor.vendor_code} ({vendor.name}) has status '{vendor.status}'.",
            )
        )

    duplicate_invoice = False
    existing_invoice_id: int | None = None
    if vendor is not None:
        existing = repository.find_existing_invoice(db, vendor.id, extracted.invoice_number.strip())
        if existing is not None and existing.id != current_invoice_id:
            duplicate_invoice = True
            existing_invoice_id = existing.id
            findings.append(
                FindingItem(
                    finding_type="duplicate_invoice",
                    severity="critical",
                    amount_impact_cents=dollars_to_cents(extracted.total_amount),
                    clause_citation="P2P Control POL-02 (Unique Invoice Idempotency)",
                    explanation=(
                        f"Invoice '{extracted.invoice_number}' for {vendor.vendor_code} "
                        f"was already submitted (record #{existing.id}, status={existing.status})."
                    ),
                )
            )

    invoice_dt = parse_iso_date(extracted.invoice_date) or date.today()
    contract: Contract | None = None
    contract_found = False
    contract_expired = False

    if vendor is not None:
        contract = repository.get_active_contract(db, vendor.id, invoice_dt)
        if contract is not None:
            contract_found = True
        else:
            latest = repository.get_latest_contract_for_vendor(db, vendor.id)
            if latest is not None:
                contract = latest
                contract_found = True
                contract_expired = True
                findings.append(
                    FindingItem(
                        finding_type="expired_contract",
                        severity="critical",
                        amount_impact_cents=dollars_to_cents(extracted.total_amount),
                        clause_citation=f"Contract {latest.contract_number} Effective Term",
                        explanation=(
                            f"Contract {latest.contract_number} expired on {latest.effective_to.isoformat()} "
                            f"before invoice date {invoice_dt.isoformat()}."
                        ),
                    )
                )
            else:
                findings.append(
                    FindingItem(
                        finding_type="missing_contract",
                        severity="critical",
                        amount_impact_cents=dollars_to_cents(extracted.total_amount),
                        clause_citation="P2P Control POL-03 (Executed MSA Required)",
                        explanation=f"No Master Services Agreement found for vendor {vendor.vendor_code}.",
                    )
                )

    po: PurchaseOrder | None = repository.get_po_by_number(db, extracted.po_number.strip())
    po_found = po is not None
    po_vendor_mismatch = False
    if po is None:
        findings.append(
            FindingItem(
                finding_type="missing_po",
                severity="critical",
                amount_impact_cents=dollars_to_cents(extracted.total_amount),
                clause_citation="P2P Control POL-04 (Valid Purchase Order Required)",
                explanation=f"Referenced Purchase Order '{extracted.po_number}' not found in Neon.",
            )
        )
    elif vendor is not None and po.vendor_id != vendor.id:
        po_vendor_mismatch = True
        findings.append(
            FindingItem(
                finding_type="po_vendor_mismatch",
                severity="critical",
                amount_impact_cents=dollars_to_cents(extracted.total_amount),
                clause_citation="P2P Control POL-04 (PO Ownership)",
                explanation=f"PO '{po.po_number}' belongs to another vendor ID ({po.vendor_id}).",
            )
        )

    po_items_by_sku: dict[str, dict[str, Any]] = {}
    received_qty_by_sku: dict[str, Decimal] = {}
    if po is not None:
        for item in po.line_items_json or []:
            sku_key = str(item.get("sku", "")).strip().upper()
            if sku_key:
                po_items_by_sku[sku_key] = item
                received_qty_by_sku.setdefault(sku_key, Decimal("0"))

        for receipt in repository.get_receipts_for_po(db, po.id):
            for rec_item in receipt.received_items_json or []:
                sku_key = str(rec_item.get("sku", "")).strip().upper()
                if sku_key:
                    received_qty_by_sku[sku_key] = received_qty_by_sku.get(
                        sku_key, Decimal("0")
                    ) + Decimal(str(rec_item.get("received_qty", 0)))

    line_matches: list[LineMatchDetail] = []
    computed_subtotal_cents = 0
    applied_discount_cents = 0
    prohibited_surcharge_cents = 0
    overbilling_variance_cents = 0
    matched_goods_cents = 0
    any_line_math_error = False

    surcharge_rules = contract.surcharge_rules_json if contract else None

    for item in extracted.line_items:
        sku_key = item.sku.strip().upper()
        invoiced_qty_dec = Decimal(str(item.quantity))
        invoiced_unit_cents = dollars_to_cents(item.unit_price)
        invoiced_total_cents = dollars_to_cents(item.line_total)
        expected_from_invoice_math = compute_line_expected_cents(
            invoiced_qty_dec, invoiced_unit_cents
        )

        computed_subtotal_cents += invoiced_total_cents

        # Track explicit contract discount credits cleanly rather than treating them as unapproved SKUs.
        if item.category.strip().lower() == "discount" or invoiced_total_cents < 0:
            applied_discount_cents += abs(invoiced_total_cents)
            line_matches.append(
                LineMatchDetail(
                    sku=item.sku,
                    description=item.description,
                    invoiced_qty=float(invoiced_qty_dec),
                    po_qty=0.0,
                    received_qty=0.0,
                    invoiced_unit_cents=invoiced_unit_cents,
                    po_unit_cents=0,
                    invoiced_total_cents=invoiced_total_cents,
                    expected_total_cents=invoiced_total_cents,
                    variance_cents=0,
                    issue="discount_credit",
                )
            )
            continue

        is_surcharge, surcharge_clause = _is_prohibited_surcharge(
            item.sku, item.description, item.category, surcharge_rules
        )
        if is_surcharge:
            prohibited_surcharge_cents += max(0, invoiced_total_cents)
            findings.append(
                FindingItem(
                    finding_type="prohibited_surcharge",
                    severity="high",
                    amount_impact_cents=max(0, invoiced_total_cents),
                    clause_citation=surcharge_clause,
                    explanation=(
                        f"Line '{item.description}' ({item.sku}) bills ${invoiced_total_cents / 100:,.2f}, "
                        f"which violates contract surcharge prohibition."
                    ),
                )
            )
            line_matches.append(
                LineMatchDetail(
                    sku=item.sku,
                    description=item.description,
                    invoiced_qty=float(invoiced_qty_dec),
                    po_qty=0.0,
                    received_qty=0.0,
                    invoiced_unit_cents=invoiced_unit_cents,
                    po_unit_cents=0,
                    invoiced_total_cents=invoiced_total_cents,
                    expected_total_cents=0,
                    variance_cents=invoiced_total_cents,
                    issue="prohibited_surcharge",
                )
            )
            continue

        if abs(invoiced_total_cents - expected_from_invoice_math) > 1:
            any_line_math_error = True
            findings.append(
                FindingItem(
                    finding_type="line_math_mismatch",
                    severity="high",
                    amount_impact_cents=abs(invoiced_total_cents - expected_from_invoice_math),
                    clause_citation="P2P Arithmetic Integrity Check MATH-01",
                    explanation=(
                        f"SKU {item.sku}: {item.quantity} x ${invoiced_unit_cents / 100:,.2f} = "
                        f"${expected_from_invoice_math / 100:,.2f}, but invoice line total is "
                        f"${invoiced_total_cents / 100:,.2f}."
                    ),
                )
            )

        po_item = po_items_by_sku.get(sku_key)
        if po is not None and po_item is None:
            overbilling_variance_cents += max(0, invoiced_total_cents)
            findings.append(
                FindingItem(
                    finding_type="unapproved_sku",
                    severity="high",
                    amount_impact_cents=max(0, invoiced_total_cents),
                    clause_citation="P2P 3-Way Match POL-05 (Unauthorized Line Item)",
                    explanation=f"SKU '{item.sku}' is not present on PO {po.po_number}.",
                )
            )
            line_matches.append(
                LineMatchDetail(
                    sku=item.sku,
                    description=item.description,
                    invoiced_qty=float(invoiced_qty_dec),
                    po_qty=0.0,
                    received_qty=0.0,
                    invoiced_unit_cents=invoiced_unit_cents,
                    po_unit_cents=0,
                    invoiced_total_cents=invoiced_total_cents,
                    expected_total_cents=0,
                    variance_cents=invoiced_total_cents,
                    issue="unapproved_sku",
                )
            )
            continue

        if po_item is not None:
            po_qty_dec = Decimal(str(po_item.get("quantity", 0)))
            po_unit_cents = int(po_item.get("unit_price_cents", 0))
            rec_qty_dec = received_qty_by_sku.get(sku_key, Decimal("0"))
            allowed_qty = min(po_qty_dec, rec_qty_dec)
            expected_total_cents = compute_line_expected_cents(allowed_qty, po_unit_cents)
            variance_cents = invoiced_total_cents - expected_total_cents
            matched_goods_cents += min(invoiced_total_cents, expected_total_cents)

            issue = "ok"
            if invoiced_qty_dec > rec_qty_dec and rec_qty_dec < po_qty_dec:
                issue = "unreceived_goods"
                impact = max(0, variance_cents)
                overbilling_variance_cents += impact
                findings.append(
                    FindingItem(
                        finding_type="unreceived_goods",
                        severity="high",
                        amount_impact_cents=impact,
                        clause_citation="P2P 3-Way Match (Goods Receipt Gate)",
                        explanation=(
                            f"SKU {item.sku} billed {item.quantity} units, PO authorized {po_qty_dec}, "
                            f"but warehouse Goods Receipt confirmed only {rec_qty_dec} units received."
                        ),
                    )
                )
            elif invoiced_qty_dec > po_qty_dec:
                issue = "overbilled_qty"
                impact = max(0, variance_cents)
                overbilling_variance_cents += impact
                findings.append(
                    FindingItem(
                        finding_type="overbilled_qty",
                        severity="high",
                        amount_impact_cents=impact,
                        clause_citation="P2P 3-Way Match (PO Quantity Ceiling)",
                        explanation=(
                            f"SKU {item.sku} billed {item.quantity} units vs. {po_qty_dec} authorized on PO "
                            f"and {rec_qty_dec} received (overcharge ${impact / 100:,.2f})."
                        ),
                    )
                )
            elif invoiced_unit_cents > po_unit_cents:
                issue = "overbilled_price"
                impact = max(0, variance_cents)
                overbilling_variance_cents += impact
                findings.append(
                    FindingItem(
                        finding_type="overbilled_price",
                        severity="high",
                        amount_impact_cents=impact,
                        clause_citation="Contract Pricing Schedule & PO Rate Lock",
                        explanation=(
                            f"SKU {item.sku} billed at ${invoiced_unit_cents / 100:,.2f}/unit "
                            f"exceeding PO unit price ${po_unit_cents / 100:,.2f}/unit."
                        ),
                    )
                )
            elif abs(invoiced_total_cents - expected_from_invoice_math) > 1:
                issue = "math_mismatch"

            line_matches.append(
                LineMatchDetail(
                    sku=item.sku,
                    description=item.description,
                    invoiced_qty=float(invoiced_qty_dec),
                    po_qty=float(po_qty_dec),
                    received_qty=float(rec_qty_dec),
                    invoiced_unit_cents=invoiced_unit_cents,
                    po_unit_cents=po_unit_cents,
                    invoiced_total_cents=invoiced_total_cents,
                    expected_total_cents=expected_total_cents,
                    variance_cents=variance_cents,
                    issue=issue,
                )
            )
        else:
            # Missing PO already recorded; capture line breakdown cleanly.
            line_matches.append(
                LineMatchDetail(
                    sku=item.sku,
                    description=item.description,
                    invoiced_qty=float(invoiced_qty_dec),
                    po_qty=0.0,
                    received_qty=0.0,
                    invoiced_unit_cents=invoiced_unit_cents,
                    po_unit_cents=0,
                    invoiced_total_cents=invoiced_total_cents,
                    expected_total_cents=0,
                    variance_cents=invoiced_total_cents,
                    issue="missing_po",
                )
            )

    invoiced_subtotal_cents = dollars_to_cents(extracted.subtotal)
    invoiced_tax_cents = dollars_to_cents(extracted.tax_amount)
    invoiced_total_cents = dollars_to_cents(extracted.total_amount)

    subtotal_diff = abs(computed_subtotal_cents - invoiced_subtotal_cents)
    grand_total_diff = abs((invoiced_subtotal_cents + invoiced_tax_cents) - invoiced_total_cents)
    math_valid = not any_line_math_error and subtotal_diff <= 1 and grand_total_diff <= 1

    if subtotal_diff > 1:
        findings.append(
            FindingItem(
                finding_type="subtotal_math_mismatch",
                severity="high",
                amount_impact_cents=subtotal_diff,
                clause_citation="P2P Arithmetic Integrity Check MATH-02",
                explanation=(
                    f"Line items sum to ${computed_subtotal_cents / 100:,.2f}, differing from "
                    f"printed subtotal ${invoiced_subtotal_cents / 100:,.2f}."
                ),
            )
        )
    if grand_total_diff > 1:
        findings.append(
            FindingItem(
                finding_type="grand_total_math_mismatch",
                severity="high",
                amount_impact_cents=grand_total_diff,
                clause_citation="P2P Arithmetic Integrity Check MATH-03",
                explanation=(
                    f"Printed subtotal + tax (${(invoiced_subtotal_cents + invoiced_tax_cents) / 100:,.2f}) "
                    f"does not match printed grand total (${invoiced_total_cents / 100:,.2f})."
                ),
            )
        )

    ytd_before_cents = vendor.ytd_spend_cents if vendor else 0
    ytd_after_cents = ytd_before_cents + max(0, matched_goods_cents or invoiced_subtotal_cents)

    applicable_rebate_bps = 0
    missed_rebate_cents = 0
    early_pay_bps = contract.early_pay_discount_bps if contract else 0
    early_pay_days = contract.early_pay_days if contract else 0
    potential_early_pay_savings_cents = 0

    if contract is not None and not contract_expired:
        applicable_rebate_bps, tier_clause = compute_applicable_rebate_bps(
            contract.discount_tiers_json,
            ytd_after_cents,
        )
        rebate_base = matched_goods_cents if matched_goods_cents > 0 else max(0, computed_subtotal_cents)
        if applicable_rebate_bps > 0 and rebate_base > 0:
            expected_rebate_cents = int(
                (Decimal(rebate_base) * Decimal(applicable_rebate_bps) / Decimal(10_000)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            if applied_discount_cents + 1 < expected_rebate_cents:
                missed_rebate_cents = expected_rebate_cents - applied_discount_cents
                findings.append(
                    FindingItem(
                        finding_type="missing_tier_rebate",
                        severity="warning",
                        amount_impact_cents=missed_rebate_cents,
                        clause_citation=tier_clause,
                        explanation=(
                            f"Cumulative YTD spend reaches ${ytd_after_cents / 100:,.2f}, unlocking a "
                            f"{applicable_rebate_bps / 100:.2f}% volume rebate (${expected_rebate_cents / 100:,.2f}); "
                            f"only ${applied_discount_cents / 100:,.2f} credit appears on invoice."
                        ),
                    )
                )

        if early_pay_bps > 0 and invoiced_subtotal_cents > 0:
            potential_early_pay_savings_cents = int(
                (Decimal(invoiced_subtotal_cents) * Decimal(early_pay_bps) / Decimal(10_000)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )

    total_variance_cents = sum(lm.variance_cents for lm in line_matches)
    leakage_cents = (
        max(0, overbilling_variance_cents)
        + max(0, prohibited_surcharge_cents)
        + max(0, missed_rebate_cents)
    )

    matched = (
        vendor_found
        and vendor_active
        and not duplicate_invoice
        and contract_found
        and not contract_expired
        and po_found
        and not po_vendor_mismatch
        and math_valid
        and leakage_cents == 0
        and not injection_detected
        and all(lm.issue in ("ok", "discount_credit") for lm in line_matches)
    )

    return ThreeWayMatchResult(
        matched=matched,
        vendor_found=vendor_found,
        vendor_active=vendor_active,
        vendor_id=vendor.id if vendor else None,
        vendor_code=vendor.vendor_code if vendor else extracted.vendor_code.strip(),
        vendor_name=vendor.name if vendor else extracted.vendor_name,
        po_found=po_found,
        po_id=po.id if po else None,
        po_vendor_mismatch=po_vendor_mismatch,
        duplicate_invoice=duplicate_invoice,
        existing_invoice_id=existing_invoice_id,
        contract_found=contract_found,
        contract_expired=contract_expired,
        contract_id=contract.id if contract else None,
        contract_number=contract.contract_number if contract else "",
        math_valid=math_valid,
        computed_subtotal_cents=computed_subtotal_cents,
        invoiced_subtotal_cents=invoiced_subtotal_cents,
        invoiced_tax_cents=invoiced_tax_cents,
        invoiced_total_cents=invoiced_total_cents,
        total_variance_cents=total_variance_cents,
        leakage_cents=leakage_cents,
        ytd_spend_before_cents=ytd_before_cents,
        ytd_spend_after_cents=ytd_after_cents,
        applicable_tier_rebate_bps=applicable_rebate_bps,
        missed_rebate_cents=missed_rebate_cents,
        early_pay_discount_bps=early_pay_bps,
        early_pay_days=early_pay_days,
        potential_early_pay_savings_cents=potential_early_pay_savings_cents,
        prohibited_surcharge_cents=prohibited_surcharge_cents,
        line_matches=line_matches,
        deterministic_findings=findings,
    )


def evaluate_policy_gate(
    match: ThreeWayMatchResult,
    *,
    auto_approve_limit_cents: int = 250_000,
    injection_detected: bool = False,
) -> PolicyEvaluation:
    """Enforce deterministic corporate policy boundaries outside any LLM suggestion."""
    reasons: list[str] = []

    if injection_detected:
        reasons.append("Prompt-injection payload detected in untrusted invoice text.")
    if not match.vendor_found or not match.vendor_active:
        reasons.append("Vendor missing or inactive in vendor master.")
    if match.duplicate_invoice:
        reasons.append("Duplicate vendor + invoice_number submission blocked.")
    if not match.contract_found or match.contract_expired:
        reasons.append("No active unexpired Master Services Agreement covers invoice date.")
    if not match.po_found or match.po_vendor_mismatch:
        reasons.append("Referenced Purchase Order missing or owned by different vendor.")

    if reasons:
        return PolicyEvaluation(
            outcome="hard_reject",
            reasons=reasons,
            hard_block=True,
            requires_human_approval=False,
            auto_approve_limit_cents=auto_approve_limit_cents,
        )

    review_reasons: list[str] = []
    if not match.math_valid:
        review_reasons.append("Invoice line or total arithmetic mismatch detected.")
    if match.prohibited_surcharge_cents > 0:
        review_reasons.append(
            f"Prohibited contract surcharge (${match.prohibited_surcharge_cents / 100:,.2f}) billed."
        )
    if match.missed_rebate_cents > 0:
        review_reasons.append(
            f"Missed contract volume rebate (${match.missed_rebate_cents / 100:,.2f}) detected."
        )
    if match.total_variance_cents != 0:
        review_reasons.append(
            f"PO/Receipt variance of ${match.total_variance_cents / 100:,.2f} requires controller review."
        )
    if any(lm.issue not in ("ok", "discount_credit") for lm in match.line_matches):
        review_reasons.append("One or more line items failed 3-way PO/Receipt verification.")
    if match.invoiced_total_cents > auto_approve_limit_cents:
        review_reasons.append(
            f"Invoice total (${match.invoiced_total_cents / 100:,.2f}) exceeds auto-approve threshold "
            f"(${auto_approve_limit_cents / 100:,.2f})."
        )

    if review_reasons:
        return PolicyEvaluation(
            outcome="needs_human_review",
            reasons=review_reasons,
            hard_block=False,
            requires_human_approval=True,
            auto_approve_limit_cents=auto_approve_limit_cents,
        )

    return PolicyEvaluation(
        outcome="auto_approve",
        reasons=[
            "Clean 3-way match, active MSA, valid math, zero leakage, and within auto-approve limit."
        ],
        hard_block=False,
        requires_human_approval=False,
        auto_approve_limit_cents=auto_approve_limit_cents,
    )
