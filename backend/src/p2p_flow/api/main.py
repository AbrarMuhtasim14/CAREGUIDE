from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from p2p_flow.api.doc_routes import doc_router
from p2p_flow.api.routes import router
from p2p_flow.config import get_settings


def _configure_logging() -> None:
    """Configure structured logging for the p2p_flow package."""
    pkg_logger = logging.getLogger("p2p_flow")
    pkg_logger.setLevel(logging.INFO)
    if not pkg_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
        )
        pkg_logger.addHandler(handler)
        pkg_logger.propagate = False


def create_app() -> FastAPI:
    """Build and configure the P2P Compliance FastAPI application."""
    _configure_logging()
    settings = get_settings()

    logging.getLogger("p2p_flow.api").info(
        "Initialized Meridian P2P Compliance API (llm_mode=%s, model=%s)",
        "live_subq_savant" if settings.has_live_subq_key else "offline_fallback",
        settings.subq_model,
    )

    app = FastAPI(
        title="Meridian P2P Compliance API",
        version="0.1.0",
        description=(
            "CrewAI Flows + SubQ Savant + Neon Postgres Procure-to-Pay "
            "invoice-to-contract compliance & async HITL approval backend."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.include_router(doc_router)
    return app


app = create_app()
