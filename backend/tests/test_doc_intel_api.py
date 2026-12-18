"""Task 7 API integration tests for multi-upload, async jobs, search, RAG, manual edits, reprocess, and cross-verify."""

from __future__ import annotations

import io
import time
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from p2p_flow.api.main import app
from p2p_flow.config import Settings, get_settings
from p2p_flow.db.engine import get_session_factory
from p2p_flow.db.models import DocumentJob, DocumentRecord

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample_invoices"


@pytest.fixture()
def doc_cleanup():
    created_doc_ids: list[int] = []
    created_job_uuids: list[str] = []

    def track(*, doc_ids: list[int] | None = None, job_uuid: str | None = None) -> None:
        if doc_ids:
            created_doc_ids.extend(doc_ids)
        if job_uuid:
            created_job_uuids.append(job_uuid)

    yield track

    sf = get_session_factory()
    with sf() as db:
        if created_doc_ids:
            for d in db.query(DocumentRecord).filter(DocumentRecord.id.in_(created_doc_ids)).all():
                p = Path(d.storage_path)
                if p.exists():
                    p.unlink(missing_ok=True)
            db.execute(delete(DocumentRecord).where(DocumentRecord.id.in_(created_doc_ids)))
        if created_job_uuids:
            db.execute(delete(DocumentJob).where(DocumentJob.job_uuid.in_(created_job_uuids)))
        db.commit()


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws.append(["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total"])
    ws.append(["INV-2026-0101", "2026-12-01", "Acme Hardware Supplies", "CareGuide Corp", "USD", 1850.0, 0.0, 1850.0])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_batch_upload_search_rag_correction_reprocess_and_cross_verify(
    offline_settings: Settings, doc_cleanup
) -> None:
    app.dependency_overrides[get_settings] = lambda: offline_settings
    try:
        with TestClient(app) as client:
            pdf_bytes = (SAMPLE_DIR / "inv_01_clean_auto_approve.pdf").read_bytes()
            xlsx_bytes = _make_xlsx_bytes()
            corrupt_bytes = b"NOT_A_VALID_PDF_PAYLOAD"

            # 1. Batch multi-file upload (sync mode=false to deterministic wait, or poll async job)
            resp = client.post(
                "/api/documents/upload?async_mode=true",
                files=[
                    ("files", ("inv_01_clean_auto_approve.pdf", pdf_bytes, "application/pdf")),
                    ("files", ("ledger.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
                    ("files", ("broken.pdf", corrupt_bytes, "application/pdf")),
                ],
            )
            assert resp.status_code == 202
            body = resp.json()
            job_uuid = body["job"]["job_uuid"]
            doc_ids = body["job"]["document_ids"]
            doc_cleanup(doc_ids=doc_ids, job_uuid=job_uuid)
            assert len(doc_ids) == 3

            # Poll background job until finished
            job_data = body["job"]
            for _ in range(30):
                j_resp = client.get(f"/api/jobs/{job_uuid}")
                assert j_resp.status_code == 200
                job_data = j_resp.json()
                if job_data["status"] in ("completed", "partial_failure", "failed"):
                    break
                time.sleep(0.2)

            assert job_data["status"] == "partial_failure"
            assert job_data["completed_files"] == 2
            assert job_data["failed_files"] == 1

            pdf_id, xlsx_id, broken_id = doc_ids

            # 2. Hybrid & semantic search + RAG
            s_resp = client.get("/api/documents/search?q=INV-2026-0101&mode=hybrid")
            assert s_resp.status_code == 200
            hits = s_resp.json()
            assert any(h["document"]["id"] == pdf_id for h in hits)

            sem_resp = client.get("/api/documents/search?q=Acme+Hardware&mode=semantic")
            assert sem_resp.status_code == 200
            assert len(sem_resp.json()) >= 1

            rag_resp = client.post(
                "/api/documents/rag-query",
                json={"question": "What is the total for INV-2026-0101?", "document_id": pdf_id},
            )
            assert rag_resp.status_code == 200
            assert rag_resp.json()["citations"]

            # 3. Manual correction clears missing customer_name on PDF
            patch_resp = client.patch(
                f"/api/documents/{pdf_id}",
                json={
                    "customer_name": "CareGuide Corp",
                    "reviewer_note": "Verified Bill-To customer from PO.",
                    "review_status": "corrected",
                },
            )
            assert patch_resp.status_code == 200
            corrected = patch_resp.json()
            assert corrected["customer_name"] == "CareGuide Corp"
            assert corrected["review_status"] == "corrected"
            assert any(ev["stage"] == "manual_correction" for ev in corrected["events"])

            # 4. Cross-verify PDF vs Excel ledger
            cv_resp = client.post(
                "/api/cross-verify",
                json={"source_document_id": pdf_id, "target_document_id": xlsx_id},
            )
            assert cv_resp.status_code == 200
            cv = cv_resp.json()
            assert cv["mode"] == "pdf_to_excel"
            assert cv["status"] in ("matched", "discrepancy")

            # 5. Reprocess failed document (still fails cleanly with error recorded)
            re_resp = client.post(f"/api/documents/{broken_id}/reprocess?async_mode=false")
            assert re_resp.status_code == 200
            assert re_resp.json()["processing_status"] == "failed"

            retry_resp = client.post(f"/api/jobs/{job_uuid}/retry?async_mode=false")
            assert retry_resp.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_live_subq_doc_intel_vision_and_rag(doc_cleanup, tmp_path: Path) -> None:
    """Live SubQ Vision + RAG verification on a scanned PNG receipt (skipped if no live key)."""
    settings = get_settings()
    if not settings.has_live_subq_key:
        pytest.skip("SUBQ_API_KEY not configured in .env; live SubQ doc-intel test skipped.")

    from PIL import Image, ImageDraw, ImageFont

    img_path = tmp_path / "live_vision_receipt.png"
    img = Image.new("RGB", (900, 650), color=(252, 252, 252))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=24)
    lines = [
        "SUPPLIER RECEIPT",
        "Invoice Number: INV-LIVE-778",
        "Invoice Date: 2026-12-05",
        "Supplier: Horizon Freight Systems",
        "Customer Name: CareGuide Corp",
        "Currency: USD",
        "1. Pallet Delivery (Qty 4 x $150.00) = $600.00",
        "Subtotal: $600.00",
        "Tax: $48.00",
        "Total: $648.00",
    ]
    for idx, line in enumerate(lines):
        draw.text((40, 35 + idx * 50), line, fill=(10, 10, 10), font=font)
    img.save(img_path, format="PNG")

    app.dependency_overrides[get_settings] = lambda: settings
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/documents/upload?async_mode=false",
                files=[("files", ("live_vision_receipt.png", img_path.read_bytes(), "image/png"))],
            )
            assert resp.status_code == 202
            body = resp.json()
            doc_id = body["documents"][0]["id"]
            doc_cleanup(doc_ids=[doc_id], job_uuid=body["job"]["job_uuid"])

            detail = client.get(f"/api/documents/{doc_id}").json()
            assert detail["extraction_mode"] == "vision_ocr"
            assert detail["invoice_number"] == "INV-LIVE-778"
            assert detail["total_cents"] == 648_00
            assert detail["processing_status"] == "completed"

            rag = client.post(
                "/api/documents/rag-query",
                json={"question": "Who is the supplier and what is the total for INV-LIVE-778?", "document_id": doc_id},
            )
            assert rag.status_code == 200
            rag_body = rag.json()
            assert rag_body["mode"] == "subq_rag"
            assert "648" in rag_body["answer"] or "Horizon" in rag_body["answer"]
    finally:
        app.dependency_overrides.clear()
