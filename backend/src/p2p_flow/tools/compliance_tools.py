from __future__ import annotations

import json
import logging
from decimal import Decimal, ROUND_HALF_UP

from crewai.tools import tool

from p2p_flow.db import repository
from p2p_flow.db.engine import get_session_factory
from p2p_flow.flow.policy import compute_applicable_rebate_bps

logger = logging.getLogger(__name__)


@tool("Fetch Vendor Contract Terms")
def fetch_vendor_contract_terms(vendor_code: str) -> str:
    """Look up a vendor's active MSA clauses, YTD spend, discount tiers, and surcharge rules in Neon Postgres."""
    logger.info("Tool fetch_vendor_contract_terms invoked vendor_code=%s", vendor_code)
    session_factory = get_session_factory()
    with session_factory() as db:
        vendor = repository.get_vendor_by_code(db, vendor_code.strip())
        if vendor is None:
            return json.dumps({"found": False, "vendor_code": vendor_code})

        contract = repository.get_latest_contract_for_vendor(db, vendor.id)
        if contract is None:
            return json.dumps(
                {
                    "found": True,
                    "vendor_code": vendor.vendor_code,
                    "vendor_name": vendor.name,
                    "status": vendor.status,
                    "ytd_spend_dollars": round(vendor.ytd_spend_cents / 100, 2),
                    "contract": None,
                }
            )

        return json.dumps(
            {
                "found": True,
                "vendor_code": vendor.vendor_code,
                "vendor_name": vendor.name,
                "status": vendor.status,
                "payment_terms": vendor.payment_terms,
                "ytd_spend_cents": vendor.ytd_spend_cents,
                "ytd_spend_dollars": round(vendor.ytd_spend_cents / 100, 2),
                "contract": {
                    "contract_number": contract.contract_number,
                    "effective_from": contract.effective_from.isoformat(),
                    "effective_to": contract.effective_to.isoformat(),
                    "early_pay_discount_bps": contract.early_pay_discount_bps,
                    "early_pay_days": contract.early_pay_days,
                    "discount_tiers": contract.discount_tiers_json,
                    "surcharge_rules": contract.surcharge_rules_json,
                    "msa_excerpt": contract.msa_text[:4500],
                },
            }
        )


@tool("Calculate Contract Rebate Impact")
def calculate_contract_rebate_impact(
    vendor_code: str,
    invoice_subtotal_cents: int,
    applied_discount_cents: int = 0,
) -> str:
    """Deterministically calculate tier volume rebate and early-pay savings using Decimal math."""
    session_factory = get_session_factory()
    with session_factory() as db:
        vendor = repository.get_vendor_by_code(db, vendor_code.strip())
        if vendor is None:
            return json.dumps({"error": f"Unknown vendor_code: {vendor_code}"})

        contract = repository.get_latest_contract_for_vendor(db, vendor.id)
        if contract is None:
            return json.dumps({"error": f"No contract for vendor {vendor_code}"})

        ytd_after = vendor.ytd_spend_cents + max(0, int(invoice_subtotal_cents))
        rebate_bps, clause = compute_applicable_rebate_bps(contract.discount_tiers_json, ytd_after)

        expected_rebate_cents = int(
            (Decimal(max(0, int(invoice_subtotal_cents))) * Decimal(rebate_bps) / Decimal(10_000)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        missed_rebate_cents = max(0, expected_rebate_cents - max(0, int(applied_discount_cents)))

        early_pay_savings_cents = int(
            (
                Decimal(max(0, int(invoice_subtotal_cents)))
                * Decimal(contract.early_pay_discount_bps)
                / Decimal(10_000)
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )

        logger.info(
            "Tool calculate_contract_rebate_impact vendor=%s subtotal_cents=%d rebate_bps=%d missed_rebate_cents=%d",
            vendor.vendor_code,
            invoice_subtotal_cents,
            rebate_bps,
            missed_rebate_cents,
        )

        return json.dumps(
            {
                "vendor_code": vendor.vendor_code,
                "ytd_before_cents": vendor.ytd_spend_cents,
                "ytd_after_cents": ytd_after,
                "applicable_rebate_bps": rebate_bps,
                "tier_clause": clause,
                "expected_rebate_cents": expected_rebate_cents,
                "applied_discount_cents": applied_discount_cents,
                "missed_rebate_cents": missed_rebate_cents,
                "early_pay_discount_bps": contract.early_pay_discount_bps,
                "early_pay_days": contract.early_pay_days,
                "early_pay_savings_cents": early_pay_savings_cents,
            }
        )
