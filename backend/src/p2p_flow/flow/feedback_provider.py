from __future__ import annotations

from typing import TYPE_CHECKING, Any

from crewai.flow import HumanFeedbackPending, HumanFeedbackProvider, PendingFeedbackContext

if TYPE_CHECKING:
    from crewai.flow.flow import Flow


class PostgresApprovalQueueProvider(HumanFeedbackProvider):
    """Non-blocking async HITL provider backed by Neon Postgres persistence.

    Raising ``HumanFeedbackPending`` instructs CrewAI Flows to persist both the
    serialized ``P2PFlowState`` (``flow_states``) and ``PendingFeedbackContext``
    (``pending_feedback``) atomically in Neon Postgres and return immediately.
    """

    def request_feedback(self, context: PendingFeedbackContext, flow: Flow[Any]) -> str:
        raise HumanFeedbackPending(
            context=context,
            callback_info={
                "queue": "neon_postgres_pending_feedback",
                "flow_id": context.flow_id,
                "method_name": context.method_name,
            },
        )
