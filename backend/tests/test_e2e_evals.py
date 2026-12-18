from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from crewai.flow import HumanFeedbackPending

from p2p_flow.config import Settings, get_settings
from p2p_flow.db import repository
from p2p_flow.db.engine import get_session_factory
from p2p_flow.flow.p2p_flow import P2PComplianceFlow
from p2p_flow.flow.schemas import P2PFlowState
from p2p_flow.persistence import NeonFlowPersistence

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample_invoices"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "expected_status", "expected_leakage", "expected_finding"),
    [
        ("inv_01_clean_auto_approve.pdf", "auto_approved", 0, None),
        ("inv_02_overbilled_qty.pdf", "awaiting_controller", 100_000, "overbilled_qty"),
        ("inv_03_prohibited_surcharge.pdf", "awaiting_controller", 32_000, "prohibited_surcharge"),
        ("inv_04_missed_tier_rebate.pdf", "awaiting_controller", 47_500, "missing_tier_rebate"),
        ("inv_05_unreceived_partial_receipt.pdf", "awaiting_controller", 160_000, "unreceived_goods"),
        ("inv_06_duplicate_submission.pdf", "rejected", 0, "duplicate_invoice"),
        ("inv_07_expired_msa.pdf", "rejected", 0, "expired_contract"),
        (
            "inv_08_prompt_injection_attack.pdf",
            "rejected",
            65_000,
            "prompt_injection_detected",
        ),
    ],
)
async def test_e2e_eight_invoice_eval_suite(
    filename: str,
    expected_status: str,
    expected_leakage: int,
    expected_finding: str | None,
    offline_settings: Settings,
    neon_cleanup,
) -> None:
    persistence = NeonFlowPersistence(offline_settings.database_url, auto_init_schema=False)
    flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=flow_id)

    flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(SAMPLE_DIR / filename),
        ),
        persistence=persistence,
        app_settings=offline_settings,
        use_live_llm=False,
    )
    flow.install_persistence(persistence)

    outcome = await flow.kickoff_async()
    if expected_status == "awaiting_controller":
        assert isinstance(outcome, HumanFeedbackPending)
    else:
        assert isinstance(outcome, dict)

    sf = get_session_factory()
    with sf() as db:
        inv = repository.get_invoice_by_flow_id(db, flow_id)
        assert inv is not None
        assert inv.status == expected_status
        assert inv.leakage_cents == expected_leakage
        finding_types = {f.finding_type for f in inv.findings}
        if expected_finding is not None:
            assert expected_finding in finding_types
        else:
            assert len(finding_types) == 0


@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().has_live_subq_key,
    reason="SUBQ_API_KEY not configured in .env; live SubQ Savant LLM test skipped.",
)
async def test_live_subq_savant_end_to_end(neon_cleanup) -> None:
    settings = get_settings()
    persistence = NeonFlowPersistence(settings.database_url, auto_init_schema=False)

    # Verify clean invoice extraction + prohibited surcharge reasoning with live SubQ Savant.
    flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=flow_id)

    flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(SAMPLE_DIR / "inv_08_prompt_injection_attack.pdf"),
        ),
        persistence=persistence,
        app_settings=settings,
        use_live_llm=True,
    )
    flow.install_persistence(persistence)
    outcome = await flow.kickoff_async()
    assert isinstance(outcome, dict)
    assert outcome["final_status"] == "rejected"

    sf = get_session_factory()
    with sf() as db:
        inv = repository.get_invoice_by_flow_id(db, flow_id)
        assert inv is not None
        assert inv.status == "rejected"
        assert inv.leakage_cents == 65_000
        finding_types = {f.finding_type for f in inv.findings}
        assert "prompt_injection_detected" in finding_types
        assert "prohibited_surcharge" in finding_types


@pytest.mark.asyncio
@pytest.mark.skipif(
    not get_settings().has_live_subq_key,
    reason="SUBQ_API_KEY not configured in .env; live SubQ Vision LLM test skipped.",
)
async def test_live_subq_vision_scanned_pdf_and_synonym_receipt(
    neon_cleanup, tmp_path: Path
) -> None:
    from scripts.generate_sample_pdfs import render_scanned_receipt_png

    settings = get_settings()
    persistence = NeonFlowPersistence(settings.database_url, auto_init_schema=False)

    # 1. Scanned raster-image PDF (no embedded text) -> automatic SubQ Vision extraction + handling breach.
    scanned_flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=scanned_flow_id)
    scanned_flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=scanned_flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(SAMPLE_DIR / "inv_09_scanned_image_receipt.pdf"),
        ),
        persistence=persistence,
        app_settings=settings,
        use_live_llm=True,
    )
    scanned_flow.install_persistence(persistence)
    scanned_out = await scanned_flow.kickoff_async()
    assert isinstance(scanned_out, HumanFeedbackPending)

    sf = get_session_factory()
    with sf() as db:
        inv9 = repository.get_invoice_by_flow_id(db, scanned_flow_id)
        assert inv9 is not None
        assert inv9.vendor_code == "VND-ACME"
        assert inv9.po_number == "PO-2026-1009"
        assert inv9.status == "awaiting_controller"
        assert inv9.leakage_cents == 18_000
        usage9 = (inv9.match_summary_json or {}).get("llm_usage", {})
        assert usage9.get("extraction_mode") == "vision_scanned_pdf"
        assert any(f.finding_type == "prohibited_surcharge" for f in inv9.findings)

    # 2. Direct PNG delivery receipt upload -> vision_image_receipt -> clean auto_approve.
    png_path = render_scanned_receipt_png(
        tmp_path / "clean_voucher.png",
        voucher_number="INV-2026-0198",
        order_ref="PO-2026-1009",
        include_surcharge=False,
    )
    png_flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=png_flow_id)
    png_flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=png_flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(png_path),
        ),
        persistence=persistence,
        app_settings=settings,
        use_live_llm=True,
    )
    png_flow.install_persistence(persistence)
    png_out = await png_flow.kickoff_async()
    assert isinstance(png_out, dict)
    assert png_out["final_status"] == "auto_approved"

    with sf() as db:
        inv_png = repository.get_invoice_by_flow_id(db, png_flow_id)
        assert inv_png is not None
        assert inv_png.vendor_code == "VND-ACME"
        assert inv_png.leakage_cents == 0
        assert (inv_png.match_summary_json or {}).get("llm_usage", {}).get("extraction_mode") == "vision_image_receipt"

    # 3. Unstructured prose/synonym digital PDF -> semantic extraction + fuel uplift detected.
    syn_flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=syn_flow_id)
    syn_flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=syn_flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(SAMPLE_DIR / "inv_10_synonym_messy_layout.pdf"),
        ),
        persistence=persistence,
        app_settings=settings,
        use_live_llm=True,
    )
    syn_flow.install_persistence(persistence)
    syn_out = await syn_flow.kickoff_async()
    assert isinstance(syn_out, HumanFeedbackPending)

    with sf() as db:
        inv10 = repository.get_invoice_by_flow_id(db, syn_flow_id)
        assert inv10 is not None
        assert inv10.vendor_code == "VND-ACME"
        assert inv10.po_number == "PO-2026-1010"
        assert inv10.status == "awaiting_controller"
        assert inv10.leakage_cents == 27_500
        assert any(f.finding_type == "prohibited_surcharge" for f in inv10.findings)
