"""Pydantic schemas for general AI Document Intelligence extraction, validation, and cross-verification."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ExtractedDocumentLineItem(BaseModel):
    """Nullable line item supporting partial/uncertain extractions without hallucination."""

    sku: str | None = Field(default=None, description="SKU/code if printed, else null.")
    description: str = Field(description="Line item description.")
    quantity: float | None = Field(default=None, description="Quantity if printed, else null.")
    unit_price: float | None = Field(default=None, description="Unit price if printed, else null.")
    line_total: float | None = Field(default=None, description="Line total if printed, else null.")
    category: str = Field(
        default="other",
        description="Line category such as hardware, service, surcharge, discount, tax, or other.",
    )


class ExtractedDocumentData(BaseModel):
    """Task 2 structured extraction payload; missing or uncertain values MUST stay null."""

    document_type: Literal["invoice", "receipt", "purchase_order", "spreadsheet", "other"] = Field(
        default="invoice",
        description="Classified document kind.",
    )
    invoice_number: str | None = Field(default=None, description="Invoice/receipt/voucher number, or null if absent.")
    invoice_date: str | None = Field(default=None, description="Invoice date in YYYY-MM-DD if known, else null.")
    due_date: str | None = Field(default=None, description="Due date in YYYY-MM-DD if printed, else null.")
    supplier_name: str | None = Field(default=None, description="Supplier/vendor legal name, or null if absent.")
    customer_name: str | None = Field(default=None, description="Customer/buyer/bill-to name, or null if absent.")
    vendor_code: str | None = Field(default=None, description="Optional internal vendor code if printed, else null.")
    po_number: str | None = Field(default=None, description="Optional PO/order reference if printed, else null.")
    currency: str | None = Field(default=None, description="Three-letter ISO currency code (e.g. USD), or null.")
    subtotal: float | None = Field(default=None, description="Pre-tax subtotal printed on document, or null.")
    tax: float | None = Field(default=None, description="Tax amount printed on document, or null.")
    shipping: float | None = Field(default=None, description="Shipping, freight, or handling charge printed in summary totals, or null.")
    discount: float | None = Field(default=None, description="Invoice-level discount amount printed in summary totals (positive number), or null.")
    total: float | None = Field(default=None, description="Grand total printed on document, or null.")
    payment_terms: str | None = Field(default=None, description="Payment terms if printed, else null.")
    line_items: list[ExtractedDocumentLineItem] = Field(
        default_factory=list,
        description="Extracted line items visible on the document.",
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Field names genuinely missing from the source document.",
    )
    uncertain_fields: list[str] = Field(
        default_factory=list,
        description="Field names with ambiguous, illegible, or low-confidence values.",
    )
    page_transcript: str = Field(
        default="",
        description="Plain-text summary/OCR transcript of visible text for search & RAG indexing.",
    )
    notes: str | None = Field(default=None, description="Factual notes printed on document, else null.")


class ValidationIssue(BaseModel):
    """Deterministic Task 3 validation finding flagging missing/bad/inconsistent data."""

    code: str
    severity: Literal["info", "warning", "error", "critical"]
    field: str
    message: str
    expected_value: str | None = None
    actual_value: str | None = None
    amount_impact_cents: int = 0


class CrossVerificationFieldDiff(BaseModel):
    """Field-level comparison between source and target document."""

    field: str
    source_value: Any = None
    target_value: Any = None
    matched: bool
    note: str = ""


class CrossVerificationSummary(BaseModel):
    """Result of PDF-to-PDF or PDF-to-Excel/CSV cross-verification."""

    mode: Literal["pdf_to_pdf", "pdf_to_excel"]
    status: Literal["matched", "discrepancy", "missing_counterpart"]
    source_document_id: int
    target_document_id: int
    matched_key: str = ""
    discrepancy_count: int = 0
    total_variance_cents: int = 0
    field_diffs: list[CrossVerificationFieldDiff] = Field(default_factory=list)
    line_discrepancies: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
