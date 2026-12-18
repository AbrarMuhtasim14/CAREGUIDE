"""Task 7 labeled-dataset benchmark & evaluation script reporting accuracy, timing, and success/failure rates."""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import openpyxl
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR / "src") not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR / "src"))

from p2p_flow.config import get_settings
from p2p_flow.doc_intel.extractor import extract_document_structured
from p2p_flow.doc_intel.validator import validate_document_data
from p2p_flow.tools.document_processor import process_any_document

EVAL_DIR = BACKEND_DIR / "data" / "eval_dataset"


def _make_pdf(path: Path, lines: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    y = 750
    for line in lines:
        c.drawString(50, y, line)
        y -= 18
    c.save()


def build_labeled_dataset(out_dir: Path) -> list[dict[str, Any]]:
    """Create a deterministic labeled benchmark dataset across PDF, Excel, CSV, TIFF, PNG, and corrupt files."""
    out_dir.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = []

    # 1. Clean digital PDF
    p1 = out_dir / "eval_01_clean.pdf"
    _make_pdf(
        p1,
        [
            "COMMERCIAL INVOICE - INV-EVAL-001",
            "Supplier: Northstar Hardware Ltd",
            "Customer Name: CareGuide Systems",
            "Invoice Date: 2026-11-10",
            "Currency: USD",
            "Subtotal: $1,200.00",
            "Tax: $96.00",
            "Total: $1,296.00",
        ],
    )
    cases.append(
        {
            "file": p1,
            "expect_success": True,
            "expect_needs_review": False,
            "ground_truth": {
                "invoice_number": "INV-EVAL-001",
                "invoice_date": "2026-11-10",
                "supplier_name": "Northstar Hardware Ltd",
                "customer_name": "CareGuide Systems",
                "currency": "USD",
                "subtotal": 1200.0,
                "tax": 96.0,
                "total": 1296.0,
            },
        }
    )

    # 2. Digital PDF with math mismatch + missing customer (should flag needs_review)
    p2 = out_dir / "eval_02_mismatch.pdf"
    _make_pdf(
        p2,
        [
            "Invoice Number: INV-EVAL-002",
            "Supplier: Meridian Freight Co",
            "Invoice Date: 2026-11-12",
            "Currency: USD",
            "Subtotal: $500.00",
            "Tax: $50.00",
            "Total: $650.00",
        ],
    )
    cases.append(
        {
            "file": p2,
            "expect_success": True,
            "expect_needs_review": True,
            "ground_truth": {
                "invoice_number": "INV-EVAL-002",
                "invoice_date": "2026-11-12",
                "supplier_name": "Meridian Freight Co",
                "customer_name": None,
                "currency": "USD",
                "subtotal": 500.0,
                "tax": 50.0,
                "total": 650.0,
            },
        }
    )

    # 3. Multi-sheet XLSX
    p3 = out_dir / "eval_03_multisheet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total"])
    ws.append(["INV-EVAL-003", "2026-11-15", "Delta Cloud Ops", "CareGuide Systems", "USD", 2400.0, 240.0, 2640.0])
    ws2 = wb.create_sheet("Details")
    ws2.append(["sku", "description", "quantity", "unit_price", "line_total"])
    ws2.append(["CLD-01", "Compute cluster", 12, 200.0, 2400.0])
    wb.save(p3)
    cases.append(
        {
            "file": p3,
            "expect_success": True,
            "expect_needs_review": False,
            "ground_truth": {
                "invoice_number": "INV-EVAL-003",
                "invoice_date": "2026-11-15",
                "supplier_name": "Delta Cloud Ops",
                "customer_name": "CareGuide Systems",
                "currency": "USD",
                "subtotal": 2400.0,
                "tax": 240.0,
                "total": 2640.0,
            },
        }
    )

    # 4. CSV spreadsheet
    p4 = out_dir / "eval_04_export.csv"
    p4.write_text(
        "invoice_number,invoice_date,supplier_name,customer_name,currency,subtotal,tax,total\n"
        "INV-EVAL-004,2026-11-18,Orbit Supplies,CareGuide Systems,EUR,300.00,30.00,330.00\n",
        encoding="utf-8",
    )
    cases.append(
        {
            "file": p4,
            "expect_success": True,
            "expect_needs_review": False,
            "ground_truth": {
                "invoice_number": "INV-EVAL-004",
                "invoice_date": "2026-11-18",
                "supplier_name": "Orbit Supplies",
                "customer_name": "CareGuide Systems",
                "currency": "EUR",
                "subtotal": 300.0,
                "tax": 30.0,
                "total": 330.0,
            },
        }
    )

    # 5. Low-contrast PNG image (tests image preprocessing + Vision OCR + quality warning flagging)
    p5 = out_dir / "eval_05_low_quality.png"
    img = Image.new("RGB", (380, 280), color=(140, 140, 140))
    draw5 = ImageDraw.Draw(img)
    font_small = ImageFont.load_default(size=16)
    lines5 = [
        "Invoice Number: INV-EVAL-005",
        "Supplier: Harbor Scans LLC",
        "Customer Name: CareGuide Systems",
        "Invoice Date: 2026-11-20",
        "Currency: USD",
        "Subtotal: $90.00",
        "Tax: $9.00",
        "Total: $99.00",
    ]
    for idx, line in enumerate(lines5):
        draw5.text((16, 16 + idx * 28), line, fill=(170, 170, 170), font=font_small)
    img.save(p5, format="PNG")
    cases.append(
        {
            "file": p5,
            "expect_success": True,
            "expect_needs_review": True,
            "vision_ground_truth": {
                "invoice_number": "INV-EVAL-005",
                "invoice_date": "2026-11-20",
                "supplier_name": "Harbor Scans LLC",
                "customer_name": "CareGuide Systems",
                "currency": "USD",
                "subtotal": 90.0,
                "tax": 9.0,
                "total": 99.0,
            },
            "ground_truth": {},
        }
    )

    # 6. Multi-frame TIFF (2 pages: page 1 header, page 2 totals)
    p6 = out_dir / "eval_06_multiframe.tiff"
    t1 = Image.new("RGB", (900, 700), color=(252, 252, 252))
    t2 = Image.new("RGB", (900, 700), color=(252, 252, 252))
    font_lg = ImageFont.load_default(size=24)
    d1 = ImageDraw.Draw(t1)
    for idx, line in enumerate(
        [
            "COMMERCIAL INVOICE - PAGE 1 OF 2",
            "Invoice Number: INV-EVAL-006",
            "Invoice Date: 2026-11-22",
            "Supplier: Pacific Imaging Co",
            "Customer Name: CareGuide Systems",
            "Line 1: Archive Scanning Batch (10 x $40.00) = $400.00",
        ]
    ):
        d1.text((40, 40 + idx * 44), line, fill=(15, 15, 15), font=font_lg)
    d2 = ImageDraw.Draw(t2)
    for idx, line in enumerate(
        [
            "COMMERCIAL INVOICE - PAGE 2 OF 2",
            "Invoice Number: INV-EVAL-006",
            "Currency: USD",
            "Subtotal: $400.00",
            "Tax: $40.00",
            "Total: $440.00",
        ]
    ):
        d2.text((40, 40 + idx * 44), line, fill=(15, 15, 15), font=font_lg)
    t1.save(p6, format="TIFF", save_all=True, append_images=[t2])
    cases.append(
        {
            "file": p6,
            "expect_success": True,
            "expect_needs_review": False,
            "offline_needs_review": True,
            "vision_ground_truth": {
                "invoice_number": "INV-EVAL-006",
                "invoice_date": "2026-11-22",
                "supplier_name": "Pacific Imaging Co",
                "customer_name": "CareGuide Systems",
                "currency": "USD",
                "subtotal": 400.0,
                "tax": 40.0,
                "total": 440.0,
            },
            "ground_truth": {},
        }
    )

    # 7. Corrupted PDF (expected failure)
    p7 = out_dir / "eval_07_corrupted.pdf"
    p7.write_bytes(b"%PDF-1.4\nCORRUPTED_STREAM_BYTES")
    cases.append({"file": p7, "expect_success": False, "expect_needs_review": True, "ground_truth": {}})

    # 8. Corrupted XLSX (expected failure)
    p8 = out_dir / "eval_08_corrupted.xlsx"
    p8.write_bytes(b"PK\x03\x04BROKEN_ZIP")
    cases.append({"file": p8, "expect_success": False, "expect_needs_review": True, "ground_truth": {}})

    return cases


def run_evaluation() -> dict[str, Any]:
    settings = get_settings()
    cases = build_labeled_dataset(EVAL_DIR)

    latencies_ms: list[float] = []
    successes = 0
    failures = 0
    matched_fields = 0
    total_fields = 0
    validation_correct = 0
    per_case: list[dict[str, Any]] = []

    for case in cases:
        file_path: Path = case["file"]
        t0 = time.perf_counter()
        try:
            proc = process_any_document(file_path)
            ext, mode, _, _ = extract_document_structured(proc, settings=settings)
            issues, needs_review = validate_document_data(
                ext,
                quality_warnings=proc.quality_warnings,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            successes += 1

            gt: dict[str, Any] = (
                case.get("vision_ground_truth") or case["ground_truth"]
                if settings.has_live_subq_key
                else case["ground_truth"]
            )
            case_matched = 0
            for field, expected in gt.items():
                total_fields += 1
                actual = getattr(ext, field)
                if isinstance(expected, float) and actual is not None:
                    ok = abs(float(actual) - expected) <= 0.01
                elif isinstance(expected, str) and isinstance(actual, str):
                    ok = expected.strip().lower() == actual.strip().lower()
                else:
                    ok = actual == expected
                if ok:
                    matched_fields += 1
                    case_matched += 1

            expected_review = (
                case["expect_needs_review"]
                if settings.has_live_subq_key
                else case.get("offline_needs_review", case["expect_needs_review"])
            )
            if needs_review == expected_review:
                validation_correct += 1

            per_case.append(
                {
                    "filename": file_path.name,
                    "status": "success",
                    "mode": mode,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "field_accuracy": (round(case_matched / len(gt), 3) if gt else None),
                    "needs_review": needs_review,
                    "issues": [i.code for i in issues],
                }
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            failures += 1
            if not case["expect_success"]:
                validation_correct += 1
            per_case.append(
                {
                    "filename": file_path.name,
                    "status": "failed",
                    "elapsed_ms": round(elapsed_ms, 2),
                    "error": str(exc),
                }
            )

    total_docs = len(cases)
    report = {
        "llm_mode": "live_subq_savant" if settings.has_live_subq_key else "offline_deterministic",
        "total_documents": total_docs,
        "success_count": successes,
        "failure_count": failures,
        "document_success_rate_pct": round((successes / total_docs) * 100.0, 2),
        "document_failure_rate_pct": round((failures / total_docs) * 100.0, 2),
        "field_extraction_accuracy_pct": round((matched_fields / max(1, total_fields)) * 100.0, 2),
        "validation_accuracy_pct": round((validation_correct / total_docs) * 100.0, 2),
        "p50_processing_ms": round(statistics.median(latencies_ms), 2),
        "max_processing_ms": round(max(latencies_ms), 2),
        "total_processing_ms": round(sum(latencies_ms), 2),
        "cases": per_case,
    }
    return report


if __name__ == "__main__":
    print(json.dumps(run_evaluation(), indent=2))
