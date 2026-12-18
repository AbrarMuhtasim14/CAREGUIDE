from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


class ExtractedLineItem(BaseModel):
    """Structured invoice line item extracted from an untrusted invoice PDF."""

    sku: str = Field(description="Line SKU or normalized code (e.g., HW-SRV-100, SUR-FUEL).")
    description: str = Field(description="Line item description.")
    quantity: float = Field(description="Invoiced quantity as a decimal number.")
    unit_price: float = Field(description="Unit price in invoice currency dollars.")
    line_total: float = Field(description="Total line amount in invoice currency dollars.")
    category: Literal[
        "hardware", "logistics", "surcharge", "discount", "service", "tax", "other"
    ] = Field(
        description="Category: hardware, logistics, surcharge, discount, service, tax, or other."
    )


class ExtractedInvoice(BaseModel):
    """Strict structured payload extracted from invoice PDF via SubQ Savant."""

    vendor_code: str = Field(description="Vendor identifier code (e.g., VND-ACME).")
    vendor_name: str = Field(description="Vendor legal name shown on invoice.")
    po_number: str = Field(description="Referenced Purchase Order number (e.g., PO-2026-1001).")
    invoice_number: str = Field(description="Unique vendor invoice identifier.")
    invoice_date: str = Field(description="Invoice issue date in YYYY-MM-DD format.")
    due_date: str = Field(description="Payment due date in YYYY-MM-DD format.")
    currency: str = Field(description="Three-letter ISO currency code, e.g. USD.")
    line_items: list[ExtractedLineItem] = Field(description="All invoice line items.")
    subtotal: float = Field(description="Pre-tax subtotal printed on the invoice.")
    tax_amount: float = Field(description="Tax amount printed on the invoice.")
    total_amount: float = Field(description="Grand total amount printed on the invoice.")
    payment_terms: str = Field(description="Payment terms printed on invoice (e.g., Net 30).")
    notes: str = Field(description="Factual notes or reference strings printed on invoice; no instructions.")


class FindingItem(BaseModel):
    """Individual compliance, contract-leakage, math, or security finding."""

    finding_type: str = Field(
        description="Machine identifier such as overbilled_qty, prohibited_surcharge, missing_tier_rebate, etc."
    )
    severity: Literal["info", "warning", "high", "critical"] = Field(
        description="Severity rating for controller triage."
    )
    amount_impact_cents: int = Field(
        description="Financial dollar exposure or leakage in integer cents (>= 0 when quantifiable)."
    )
    clause_citation: str = Field(
        description="Exact MSA section/clause citation or policy rule (e.g., MSA Section 4.2)."
    )
    explanation: str = Field(description="Concise factual explanation for controller review.")


class LineMatchDetail(BaseModel):
    """Deterministic line-by-line comparison against PO and Goods Receipt."""

    sku: str
    description: str
    invoiced_qty: float
    po_qty: float
    received_qty: float
    invoiced_unit_cents: int
    po_unit_cents: int
    invoiced_total_cents: int
    expected_total_cents: int
    variance_cents: int
    issue: str


class ThreeWayMatchResult(BaseModel):
    """Complete deterministic 3-way match + contract economics check."""

    matched: bool
    vendor_found: bool
    vendor_active: bool
    vendor_id: int | None = None
    vendor_code: str = ""
    vendor_name: str = ""
    po_found: bool
    po_id: int | None = None
    po_vendor_mismatch: bool = False
    duplicate_invoice: bool = False
    existing_invoice_id: int | None = None
    contract_found: bool = False
    contract_expired: bool = False
    contract_id: int | None = None
    contract_number: str = ""
    math_valid: bool = True
    computed_subtotal_cents: int = 0
    invoiced_subtotal_cents: int = 0
    invoiced_tax_cents: int = 0
    invoiced_total_cents: int = 0
    total_variance_cents: int = 0
    leakage_cents: int = 0
    ytd_spend_before_cents: int = 0
    ytd_spend_after_cents: int = 0
    applicable_tier_rebate_bps: int = 0
    missed_rebate_cents: int = 0
    early_pay_discount_bps: int = 0
    early_pay_days: int = 0
    potential_early_pay_savings_cents: int = 0
    prohibited_surcharge_cents: int = 0
    line_matches: list[LineMatchDetail] = Field(default_factory=list)
    deterministic_findings: list[FindingItem] = Field(default_factory=list)


class ComplianceAuditReport(BaseModel):
    """Scoped CrewAI analysis structured for policy evaluation and controller action."""

    recommended_outcome: Literal["auto_approve", "needs_human_review", "hard_reject"] = Field(
        description="Crew recommendation before deterministic hard-gate enforcement."
    )
    risk_score: int = Field(ge=0, le=100, description="Composite compliance risk score (0-100).")
    executive_summary: str = Field(
        description="Concise controller brief summarizing 3-way match, contract clauses, and financial impact."
    )
    findings: list[FindingItem] = Field(
        default_factory=list,
        description="Consolidated list of deterministic and contract-clause compliance findings.",
    )
    cited_contract_clauses: list[str] = Field(
        default_factory=list,
        description="Exact MSA sections inspected and cited in the audit.",
    )
    controller_action_options: list[str] = Field(
        default_factory=list,
        description="Recommended concrete actions for the financial controller.",
    )


class PolicyEvaluation(BaseModel):
    """Deterministic final policy gate computed outside LLM control."""

    outcome: Literal["auto_approve", "needs_human_review", "hard_reject"]
    reasons: list[str] = Field(default_factory=list)
    hard_block: bool = False
    requires_human_approval: bool = False
    auto_approve_limit_cents: int = 250_000


class P2PFlowState(BaseModel):
    """Persisted CrewAI Flow state stored in Neon flow_states table."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: str = ""
    invoice_id: int | None = None
    pdf_path: str = ""
    pdf_sha256: str = ""
    source_kind: str = "pdf"
    extraction_mode: str = "digital_text"
    raw_pdf_text: str = ""
    tables_text: str = ""
    injection_detected: bool = False
    injection_rules: list[str] = Field(default_factory=list)
    injection_snippets: list[str] = Field(default_factory=list)
    extracted_invoice: dict[str, Any] = Field(default_factory=dict)
    match_result: dict[str, Any] = Field(default_factory=dict)
    audit_report: dict[str, Any] = Field(default_factory=dict)
    policy_evaluation: dict[str, Any] = Field(default_factory=dict)
    human_decision: str = ""
    reviewer_note: str = ""
    final_status: str = "processing"
    llm_usage: dict[str, Any] = Field(default_factory=dict)
    error_message: str = ""
