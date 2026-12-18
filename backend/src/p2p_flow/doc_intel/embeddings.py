"""Document chunking and 384-dimensional vector embeddings for pgvector RAG."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

import numpy as np
from openai import OpenAI

from p2p_flow.config import Settings, get_settings
from p2p_flow.tools.document_processor import ProcessedDocument

logger = logging.getLogger(__name__)

EMBEDDING_DIM = 384
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


@dataclass(frozen=True)
class ChunkCandidate:
    """Text chunk with page/sheet provenance ready for embedding and DB storage."""

    chunk_index: int
    page_start: int
    page_end: int
    sheet_name: str | None
    content_text: str
    metadata: dict[str, Any]


def _signed_hash_projection(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    """Deterministic L2-normalized 384-dim dense vector combining word + char n-grams.

    Provides zero-cost semantic-similarity matching for numbers, SKUs, supplier names,
    and financial phrases without requiring external GPU models or paid API calls.
    """
    vec = np.zeros(dim, dtype=np.float32)
    norm_text = " ".join(text.lower().split())
    if not norm_text:
        vec[0] = 1.0
        return vec.tolist()

    tokens = _TOKEN_RE.findall(norm_text)
    features: list[tuple[str, float]] = []

    for i, tok in enumerate(tokens):
        features.append((f"w:{tok}", 2.0))
        if i + 1 < len(tokens):
            features.append((f"b:{tok}_{tokens[i + 1]}", 1.5))
        if len(tok) >= 4:
            for j in range(len(tok) - 2):
                features.append((f"c:{tok[j : j + 3]}", 0.6))

    if not features:
        features.append((f"raw:{norm_text[:64]}", 1.0))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        bucket = val % dim
        sign = 1.0 if ((val >> 16) & 1) == 0 else -1.0
        vec[bucket] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    else:
        vec[0] = 1.0
    return [round(float(x), 6) for x in vec.tolist()]


def embed_texts(texts: list[str], settings: Settings | None = None) -> list[list[float]]:
    """Embed a batch of chunk strings into 384-dim normalized vectors."""
    if not texts:
        return []

    cfg = settings or get_settings()
    if (
        cfg.embedding_provider.lower() in ("subq", "openai")
        and cfg.has_live_subq_key
    ):
        try:
            client = OpenAI(api_key=cfg.subq_api_key, base_url=cfg.subq_base_url, timeout=30.0)
            resp = client.embeddings.create(
                model=cfg.embedding_model,
                input=[t[:8000] for t in texts],
                dimensions=EMBEDDING_DIM,
            )
            return [list(item.embedding[:EMBEDDING_DIM]) for item in resp.data]
        except Exception as exc:
            logger.warning("Remote embedding call failed (%s); falling back to local 384-dim embedder.", exc)

    return [_signed_hash_projection(t, dim=EMBEDDING_DIM) for t in texts]


def embed_text(text: str, settings: Settings | None = None) -> list[float]:
    """Embed a single string into a 384-dim normalized vector."""
    return embed_texts([text], settings=settings)[0]


def _split_text_windows(text: str, *, max_chars: int = 1200, overlap: int = 180) -> list[str]:
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]

    windows: list[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + max_chars)
        if end < len(clean):
            nl = clean.rfind("\n", start + max_chars // 2, end)
            if nl > start:
                end = nl
        snippet = clean[start:end].strip()
        if snippet:
            windows.append(snippet)
        if end >= len(clean):
            break
        start = max(start + 1, end - overlap)
    return windows


def chunk_document_content(
    processed: ProcessedDocument,
    *,
    structured_summary: str = "",
    page_transcripts: dict[int, str] | None = None,
    max_chars: int = 1200,
) -> list[ChunkCandidate]:
    """Chunk multi-page PDFs, OCR transcripts, or multi-sheet spreadsheets for RAG."""
    chunks: list[ChunkCandidate] = []
    idx = 0

    if structured_summary.strip():
        chunks.append(
            ChunkCandidate(
                chunk_index=idx,
                page_start=1,
                page_end=max(1, processed.page_count),
                sheet_name=None,
                content_text=structured_summary.strip(),
                metadata={"kind": "structured_summary", "filename": processed.filename},
            )
        )
        idx += 1

    if processed.source_kind == "spreadsheet":
        for sheet in processed.sheets:
            for window in _split_text_windows(sheet.text_summary, max_chars=max_chars):
                chunks.append(
                    ChunkCandidate(
                        chunk_index=idx,
                        page_start=1,
                        page_end=1,
                        sheet_name=sheet.sheet_name,
                        content_text=window,
                        metadata={"kind": "spreadsheet_sheet", "sheet": sheet.sheet_name},
                    )
                )
                idx += 1
        return chunks

    transcript_map = page_transcripts or {}
    for page in processed.pages:
        parts = [
            p.strip()
            for p in (
                page.raw_text,
                page.tables_text,
                transcript_map.get(page.page_number, ""),
            )
            if p and p.strip()
        ]
        combined = "\n".join(parts)
        for window in _split_text_windows(combined, max_chars=max_chars):
            chunks.append(
                ChunkCandidate(
                    chunk_index=idx,
                    page_start=page.page_number,
                    page_end=page.page_number,
                    sheet_name=None,
                    content_text=window,
                    metadata={"kind": "page_text", "page": page.page_number},
                )
            )
            idx += 1

    return chunks
