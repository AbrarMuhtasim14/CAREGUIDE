"""Neon Postgres implementation of CrewAI FlowPersistence."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from typing import TYPE_CHECKING, Any

from crewai.flow.persistence.base import FlowPersistence, FlowStateHistoryRecord
from crewai_core.constants import DEFAULT_HISTORY_LIMIT, MAX_HISTORY_LIMIT
from pydantic import BaseModel, Field, PrivateAttr, model_validator
from sqlalchemy import Engine, text
from typing_extensions import Self

from p2p_flow.config import normalize_psycopg_url
from p2p_flow.db.engine import build_runtime_engine

if TYPE_CHECKING:
    from crewai.flow.async_feedback.types import PendingFeedbackContext


def _json_default(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        try:
            return obj.model_dump(mode="json")
        except Exception:
            return obj.model_dump(mode="python")
    if isinstance(obj, (set, tuple)):
        return list(obj)
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    return str(obj)


class NeonFlowPersistence(FlowPersistence):
    """Durable CrewAI Flow state & pending HITL persistence backed by Neon Postgres."""

    persistence_type: str = Field(default="NeonFlowPersistence")
    database_url: str
    auto_init_schema: bool = Field(default=True)
    _engine: Engine | None = PrivateAttr(default=None)

    def __init__(self, database_url: str | None = None, /, **kwargs: Any) -> None:
        if database_url is not None:
            kwargs["database_url"] = normalize_psycopg_url(database_url)
        elif "database_url" in kwargs:
            kwargs["database_url"] = normalize_psycopg_url(kwargs["database_url"])
        super().__init__(**kwargs)

    @model_validator(mode="after")
    def _setup(self) -> Self:
        self._engine = build_runtime_engine(self.database_url)
        if self.auto_init_schema:
            self.init_db()
        return self

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = build_runtime_engine(self.database_url)
        return self._engine

    def init_db(self) -> None:
        """Create CrewAI persistence tables idempotently in Neon Postgres."""
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS flow_states (
                        id SERIAL PRIMARY KEY,
                        flow_uuid VARCHAR(128) NOT NULL,
                        method_name VARCHAR(128) NOT NULL,
                        timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        state_json JSONB NOT NULL
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE INDEX IF NOT EXISTS idx_flow_states_uuid
                    ON flow_states(flow_uuid)
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE IF NOT EXISTS pending_feedback (
                        id SERIAL PRIMARY KEY,
                        flow_uuid VARCHAR(128) NOT NULL UNIQUE,
                        context_json JSONB NOT NULL,
                        state_json JSONB NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE INDEX IF NOT EXISTS idx_pending_feedback_uuid
                    ON pending_feedback(flow_uuid)
                    """
                )
            )

    @staticmethod
    def _to_state_dict(state_data: dict[str, Any] | BaseModel) -> dict[str, Any]:
        if isinstance(state_data, BaseModel):
            try:
                return state_data.model_dump(mode="json")
            except Exception:
                return state_data.model_dump(mode="python")
        if isinstance(state_data, dict):
            return state_data
        raise ValueError(
            f"state_data must be a Pydantic BaseModel or dict, got {type(state_data)}"
        )

    def save_state(
        self,
        flow_uuid: str,
        method_name: str,
        state_data: dict[str, Any] | BaseModel,
    ) -> None:
        state_dict = self._to_state_dict(state_data)
        serialized = json.dumps(state_dict, default=_json_default)
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO flow_states (flow_uuid, method_name, timestamp, state_json)
                    VALUES (:flow_uuid, :method_name, :ts, CAST(:state_json AS JSONB))
                    """
                ),
                {
                    "flow_uuid": flow_uuid,
                    "method_name": method_name,
                    "ts": datetime.now(timezone.utc),
                    "state_json": serialized,
                },
            )

    def load_state(self, flow_uuid: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT state_json
                    FROM flow_states
                    WHERE flow_uuid = :flow_uuid
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ),
                {"flow_uuid": flow_uuid},
            ).fetchone()
        if not row:
            return None
        payload = row[0]
        if isinstance(payload, str):
            payload = json.loads(payload)
        return payload if isinstance(payload, dict) else None

    def list_state_history(
        self,
        flow_uuid: str,
        *,
        limit: int = DEFAULT_HISTORY_LIMIT,
        offset: int = 0,
    ) -> list[FlowStateHistoryRecord]:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_HISTORY_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_HISTORY_LIMIT}, got {limit!r}")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError(f"offset must be >= 0, got {offset!r}")

        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT id, method_name, timestamp
                    FROM flow_states
                    WHERE flow_uuid = :flow_uuid
                    ORDER BY id ASC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {"flow_uuid": flow_uuid, "limit": limit, "offset": offset},
            ).fetchall()

        records: list[FlowStateHistoryRecord] = []
        for row_id, method_name, ts in rows:
            if isinstance(ts, str):
                ts = datetime.fromisoformat(ts)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            records.append(FlowStateHistoryRecord(id=row_id, method_name=method_name, timestamp=ts))
        return records

    def save_pending_feedback(
        self,
        flow_uuid: str,
        context: PendingFeedbackContext,
        state_data: dict[str, Any] | BaseModel,
    ) -> None:
        state_dict = self._to_state_dict(state_data)
        state_json = json.dumps(state_dict, default=_json_default)
        context_json = json.dumps(context.to_dict(), default=_json_default)
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO flow_states (flow_uuid, method_name, timestamp, state_json)
                    VALUES (:flow_uuid, :method_name, :ts, CAST(:state_json AS JSONB))
                    """
                ),
                {
                    "flow_uuid": flow_uuid,
                    "method_name": context.method_name,
                    "ts": now,
                    "state_json": state_json,
                },
            )
            conn.execute(
                text(
                    """
                    INSERT INTO pending_feedback (flow_uuid, context_json, state_json, created_at)
                    VALUES (:flow_uuid, CAST(:context_json AS JSONB), CAST(:state_json AS JSONB), :created_at)
                    ON CONFLICT (flow_uuid) DO UPDATE SET
                        context_json = EXCLUDED.context_json,
                        state_json = EXCLUDED.state_json,
                        created_at = EXCLUDED.created_at
                    """
                ),
                {
                    "flow_uuid": flow_uuid,
                    "context_json": context_json,
                    "state_json": state_json,
                    "created_at": now,
                },
            )

    def load_pending_feedback(
        self,
        flow_uuid: str,
    ) -> tuple[dict[str, Any], PendingFeedbackContext] | None:
        from crewai.flow.async_feedback.types import PendingFeedbackContext

        with self.engine.connect() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT state_json, context_json
                    FROM pending_feedback
                    WHERE flow_uuid = :flow_uuid
                    """
                ),
                {"flow_uuid": flow_uuid},
            ).fetchone()

        if not row:
            return None
        state_dict = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        context_dict = json.loads(row[1]) if isinstance(row[1], str) else row[1]
        context = PendingFeedbackContext.from_dict(context_dict)
        return (state_dict, context)

    def clear_pending_feedback(self, flow_uuid: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                text("DELETE FROM pending_feedback WHERE flow_uuid = :flow_uuid"),
                {"flow_uuid": flow_uuid},
            )
