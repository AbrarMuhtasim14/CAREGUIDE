"""Document Intelligence modules for Task 1.3 (extraction, validation, RAG, cross-verification)."""

from p2p_flow.doc_intel.cross_verifier import cross_verify_documents
from p2p_flow.doc_intel.embeddings import chunk_document_content, embed_text, embed_texts
from p2p_flow.doc_intel.extractor import extract_document_structured
from p2p_flow.doc_intel.schemas import (
    CrossVerificationSummary,
    ExtractedDocumentData,
    ExtractedDocumentLineItem,
    ValidationIssue,
)
from p2p_flow.doc_intel.validator import validate_document_data

__all__ = [
    "CrossVerificationSummary",
    "ExtractedDocumentData",
    "ExtractedDocumentLineItem",
    "ValidationIssue",
    "chunk_document_content",
    "cross_verify_documents",
    "embed_text",
    "embed_texts",
    "extract_document_structured",
    "validate_document_data",
]
