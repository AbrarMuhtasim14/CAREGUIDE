from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from crewai.flow import HumanFeedbackPending, PendingFeedbackContext

from p2p_flow.config import Settings, get_settings
from p2p_flow.db import repository
from p2p_flow.db.engine import get_session_factory
from p2p_flow.flow.p2p_flow import P2PComplianceFlow
from p2p_flow.flow.schemas import P2PFlowState
from p2p_flow.persistence import NeonFlowPersistence

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample_invoices"


def test_neon_flow_persistence_state_and_pending_roundtrip(neon_cleanup) -> None:
    cfg = get_settings()
    persistence = NeonFlowPersistence(cfg.database_url, auto_init_schema=False)
    flow_uuid = f"test-persist-{uuid.uuid4().hex[:10]}"
    neon_cleanup(flow_id=flow_uuid)

    state = P2PFlowState(id=flow_uuid, pdf_path="sample.pdf", final_status="awaiting_controller")
    persistence.save_state(flow_uuid, "audit_and_gate", state)

    loaded = persistence.load_state(flow_uuid)
    assert loaded is not None
    assert loaded["id"] == flow_uuid
    assert loaded["final_status"] == "awaiting_controller"

    history = persistence.list_state_history(flow_uuid)
    assert len(history) == 1
    assert history[0].method_name == "audit_and_gate"

    ctx = PendingFeedbackContext(
        flow_id=flow_uuid,
        flow_class="p2p_flow.flow.p2p_flow.P2PComplianceFlow",
        method_name="request_controller_review",
        method_output={"invoice_number": "INV-TEST"},
        message="Review test",
        emit=["approved", "disputed", "rejected"],
        default_outcome="disputed",
    )
    persistence.save_pending_feedback(flow_uuid, ctx, state.model_dump(mode="json"))

    restored = persistence.load_pending_feedback(flow_uuid)
    assert restored is not None
    restored_state, restored_ctx = restored
    assert restored_state["final_status"] == "awaiting_controller"
    assert restored_ctx.flow_id == flow_uuid
    assert restored_ctx.emit == ["approved", "disputed", "rejected"]

    persistence.clear_pending_feedback(flow_uuid)
    assert persistence.load_pending_feedback(flow_uuid) is None


@pytest.mark.asyncio
async def test_p2p_flow_pause_and_resume_against_neon(
    offline_settings: Settings, neon_cleanup
) -> None:
    persistence = NeonFlowPersistence(offline_settings.database_url, auto_init_schema=False)
    flow_id = str(uuid.uuid4())
    neon_cleanup(flow_id=flow_id)

    flow = P2PComplianceFlow(
        initial_state=P2PFlowState(
            id=flow_id,
            correlation_id=uuid.uuid4().hex,
            pdf_path=str(SAMPLE_DIR / "inv_03_prohibited_surcharge.pdf"),
        ),
        persistence=persistence,
        app_settings=offline_settings,
        use_live_llm=False,
    )
    flow.install_persistence(persistence)

    paused = await flow.kickoff_async()
    assert isinstance(paused, HumanFeedbackPending)
    assert paused.context.flow_id == flow_id
    assert persistence.load_pending_feedback(flow_id) is not None

    sf = get_session_factory()
    with sf() as db:
        inv_before = repository.get_invoice_by_flow_id(db, flow_id)
        assert inv_before is not None
        assert inv_before.status == "awaiting_controller"
        assert inv_before.leakage_cents == 32_000

    resumed_flow = P2PComplianceFlow.from_pending(
        flow_id,
        persistence,
        app_settings=offline_settings,
        use_live_llm=False,
    )
    resumed_flow.install_persistence(persistence)
    resumed_flow.state.reviewer_note = "Disputing $320 SUR-FUEL charge under MSA Section 5.1"
    result = await resumed_flow.resume_async("disputed")
    assert isinstance(result, dict)
    assert result["final_status"] == "disputed"

    with sf() as db:
        inv_after = repository.get_invoice_by_flow_id(db, flow_id)
        assert inv_after is not None
        assert inv_after.status == "disputed"
        assert "MSA Section 5.1" in (inv_after.reviewer_note or "")
