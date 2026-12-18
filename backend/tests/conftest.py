from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, update

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from p2p_flow.config import Settings, get_settings  # noqa: E402
from p2p_flow.db.engine import get_session_factory  # noqa: E402
from p2p_flow.db.models import (  # noqa: E402
    AuditLog,
    FlowStateRecord,
    Invoice,
    PendingFeedbackRecord,
    Vendor,
)
from scripts.generate_sample_pdfs import generate_all_pdfs  # noqa: E402
from scripts.seed_neon import seed_database  # noqa: E402

SAMPLE_DIR = BACKEND_DIR / "data" / "sample_invoices"


@pytest.fixture(scope="session", autouse=True)
def ensure_pdfs_and_seeded_neon() -> None:
    """Ensure deterministic test PDFs and baseline Neon records exist before tests."""
    generate_all_pdfs(overwrite=False)
    seed_database()


@pytest.fixture()
def offline_settings() -> Settings:
    """Return a Settings copy with empty SUBQ_API_KEY for deterministic offline tests."""
    base = get_settings()
    return base.model_copy(update={"subq_api_key": ""})


@pytest.fixture()
def neon_cleanup():
    """Track created flow/invoice IDs and remove test artifacts from Neon on teardown."""
    created_flow_ids: list[str] = []
    created_invoice_ids: list[int] = []
    created_paths: list[Path] = []

    def track(
        *,
        flow_id: str | None = None,
        invoice_id: int | None = None,
        file_path: Path | None = None,
    ) -> None:
        if flow_id:
            created_flow_ids.append(flow_id)
        if invoice_id:
            created_invoice_ids.append(invoice_id)
        if file_path:
            created_paths.append(file_path)

    yield track

    sf = get_session_factory()
    with sf() as db:
        if created_flow_ids:
            db.execute(
                delete(PendingFeedbackRecord).where(
                    PendingFeedbackRecord.flow_uuid.in_(created_flow_ids)
                )
            )
            db.execute(
                delete(FlowStateRecord).where(FlowStateRecord.flow_uuid.in_(created_flow_ids))
            )
            db.execute(delete(AuditLog).where(AuditLog.flow_id.in_(created_flow_ids)))
            db.execute(delete(Invoice).where(Invoice.flow_id.in_(created_flow_ids)))
        if created_invoice_ids:
            db.execute(delete(AuditLog).where(AuditLog.invoice_id.in_(created_invoice_ids)))
            db.execute(delete(Invoice).where(Invoice.id.in_(created_invoice_ids)))

        # Restore seeded baseline YTD spend after any auto-approved/approved test invoices.
        db.execute(
            update(Vendor)
            .where(Vendor.vendor_code == "VND-ACME")
            .values(ytd_spend_cents=9_150_000)
        )
        db.execute(
            update(Vendor)
            .where(Vendor.vendor_code == "VND-LOGIX")
            .values(ytd_spend_cents=3_000_000)
        )
        db.commit()

    for path in created_paths:
        if path.exists():
            path.unlink(missing_ok=True)
