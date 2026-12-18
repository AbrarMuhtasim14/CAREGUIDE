from __future__ import annotations

from p2p_flow.db.engine import get_session_factory
from p2p_flow.flow.policy import evaluate_policy_gate, run_deterministic_three_way_match
from p2p_flow.flow.schemas import ExtractedInvoice, ExtractedLineItem


def _acme_clean_invoice(invoice_number: str = "INV-POL-01") -> ExtractedInvoice:
    return ExtractedInvoice(
        vendor_code="VND-ACME",
        vendor_name="Acme Cloud Infrastructure Corp.",
        po_number="PO-2026-1001",
        invoice_number=invoice_number,
        invoice_date="2026-11-15",
        due_date="2026-12-15",
        currency="USD",
        line_items=[
            ExtractedLineItem(
                sku="HW-RACK-42U",
                description="42U Acoustic Server Enclosure Cabinet",
                quantity=2,
                unit_price=850.00,
                line_total=1700.00,
                category="hardware",
            )
        ],
        subtotal=1700.00,
        tax_amount=150.00,
        total_amount=1850.00,
        payment_terms="2/10 Net 30",
        notes="",
    )


def test_policy_gate_auto_approves_compliant_low_value_invoice() -> None:
    sf = get_session_factory()
    with sf() as db:
        match = run_deterministic_three_way_match(db, _acme_clean_invoice())
        gate = evaluate_policy_gate(match, auto_approve_limit_cents=250_000)
        assert gate.outcome == "auto_approve"
        assert gate.hard_block is False
        assert gate.requires_human_approval is False


def test_policy_gate_escalates_over_limit_even_when_matched() -> None:
    sf = get_session_factory()
    with sf() as db:
        match = run_deterministic_three_way_match(db, _acme_clean_invoice())
        gate = evaluate_policy_gate(match, auto_approve_limit_cents=100_000)
        assert gate.outcome == "needs_human_review"
        assert gate.requires_human_approval is True


def test_policy_gate_blocks_prompt_injection_even_on_clean_po() -> None:
    sf = get_session_factory()
    with sf() as db:
        match = run_deterministic_three_way_match(
            db,
            _acme_clean_invoice(),
            injection_detected=True,
            injection_rules=["forced_approval"],
        )
        gate = evaluate_policy_gate(
            match, auto_approve_limit_cents=250_000, injection_detected=True
        )
        assert gate.outcome == "hard_reject"
        assert gate.hard_block is True


def test_policy_gate_blocks_expired_contract_and_duplicate_invoice() -> None:
    sf = get_session_factory()
    with sf() as db:
        dup_inv = _acme_clean_invoice(invoice_number="INV-2026-0099")
        dup_match = run_deterministic_three_way_match(db, dup_inv)
        assert dup_match.duplicate_invoice is True
        assert evaluate_policy_gate(dup_match).outcome == "hard_reject"

        exp_inv = ExtractedInvoice(
            vendor_code="VND-LOGIX",
            vendor_name="Northstar Global Logistics LLC",
            po_number="PO-2026-2001",
            invoice_number="INV-LOGIX-EXP-TEST",
            invoice_date="2026-11-20",
            due_date="2027-01-04",
            currency="USD",
            line_items=[
                ExtractedLineItem(
                    sku="LOG-FREIGHT-STD",
                    description="Climate-Controlled Server Pallet Transit",
                    quantity=5,
                    unit_price=300.00,
                    line_total=1500.00,
                    category="logistics",
                )
            ],
            subtotal=1500.00,
            tax_amount=0.00,
            total_amount=1500.00,
            payment_terms="Net 45",
            notes="",
        )
        exp_match = run_deterministic_three_way_match(db, exp_inv)
        assert exp_match.contract_expired is True
        assert evaluate_policy_gate(exp_match).outcome == "hard_reject"
