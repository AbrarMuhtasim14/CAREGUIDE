from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml
from crewai import Agent, Crew, Process, Task

logger = logging.getLogger(__name__)

from p2p_flow.config import Settings, get_settings
from p2p_flow.flow.schemas import ComplianceAuditReport, ThreeWayMatchResult
from p2p_flow.llm.subq_factory import build_subq_llm
from p2p_flow.tools.compliance_tools import (
    calculate_contract_rebate_impact,
    fetch_vendor_contract_terms,
)

CONFIG_DIR = Path(__file__).resolve().parent / "config"


def build_fallback_audit_report(
    *,
    match: ThreeWayMatchResult,
    injection_detected: bool,
    auto_approve_limit_cents: int,
) -> ComplianceAuditReport:
    """Deterministic fallback report when SubQ API key is absent or offline mode is requested."""
    hard_block = (
        injection_detected
        or not match.vendor_found
        or not match.vendor_active
        or match.duplicate_invoice
        or not match.contract_found
        or match.contract_expired
        or not match.po_found
        or match.po_vendor_mismatch
    )

    if hard_block:
        outcome = "hard_reject"
        risk_score = 96
        actions = [
            "Reject invoice immediately",
            "Notify vendor compliance contact with rejection reason",
            "Preserve audit SHA-256 trail",
        ]
    elif (
        not match.math_valid
        or match.leakage_cents > 0
        or match.total_variance_cents != 0
        or any(lm.issue not in ("ok", "discount_credit") for lm in match.line_matches)
        or match.invoiced_total_cents > auto_approve_limit_cents
    ):
        outcome = "needs_human_review"
        risk_score = min(90, 45 + (len(match.deterministic_findings) * 15))
        actions = [
            "Approve with controller override",
            "Dispute variance / prohibited charges with vendor",
            "Reject and request revised credit-adjusted invoice",
        ]
    else:
        outcome = "auto_approve"
        risk_score = 10
        actions = ["Auto-approve for scheduled ERP payment run"]

    clauses = list(
        dict.fromkeys(
            f.clause_citation for f in match.deterministic_findings if f.clause_citation
        )
    )
    if match.contract_number and not clauses:
        clauses.append(f"Contract {match.contract_number} Standard Terms")

    if match.deterministic_findings:
        summary_lines = "; ".join(
            f"{f.finding_type} (${f.amount_impact_cents / 100:,.2f})"
            for f in match.deterministic_findings[:4]
        )
        summary = (
            f"3-way match surfaced {len(match.deterministic_findings)} compliance issue(s): "
            f"{summary_lines}. Total estimated leakage: ${match.leakage_cents / 100:,.2f}."
        )
    else:
        summary = (
            f"All line items matched PO & Goods Receipt under {match.contract_number or 'active MSA'}. "
            f"Total ${match.invoiced_total_cents / 100:,.2f}; leakage $0.00."
        )

    return ComplianceAuditReport(
        recommended_outcome=outcome,
        risk_score=risk_score,
        executive_summary=summary,
        findings=match.deterministic_findings,
        cited_contract_clauses=clauses,
        controller_action_options=actions,
    )


class ComplianceCrew:
    """Two-agent CrewAI Crew backed by SubQ Savant for scoped P2P contract auditing."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        with (CONFIG_DIR / "agents.yaml").open("r", encoding="utf-8") as f:
            self.agents_config: dict[str, Any] = yaml.safe_load(f)
        with (CONFIG_DIR / "tasks.yaml").open("r", encoding="utf-8") as f:
            self.tasks_config: dict[str, Any] = yaml.safe_load(f)

    def build_crew(self) -> Crew:
        auditor_llm = build_subq_llm(
            reasoning_effort="low",
            prompt_cache_key="p2p-auditor-v1",
            settings=self.settings,
        )
        briefer_llm = build_subq_llm(
            reasoning_effort="high",
            prompt_cache_key="p2p-briefer-v1",
            settings=self.settings,
        )

        auditor_cfg = self.agents_config["contract_auditor"]
        briefer_cfg = self.agents_config["controller_briefer"]

        contract_auditor = Agent(
            role=auditor_cfg["role"],
            goal=auditor_cfg["goal"],
            backstory=auditor_cfg["backstory"],
            tools=[fetch_vendor_contract_terms, calculate_contract_rebate_impact],
            llm=auditor_llm,
            verbose=False,
            allow_delegation=False,
        )

        controller_briefer = Agent(
            role=briefer_cfg["role"],
            goal=briefer_cfg["goal"],
            backstory=briefer_cfg["backstory"],
            llm=briefer_llm,
            verbose=False,
            allow_delegation=False,
        )

        audit_task_cfg = self.tasks_config["audit_contract_compliance"]
        audit_task = Task(
            description=audit_task_cfg["description"],
            expected_output=audit_task_cfg["expected_output"],
            agent=contract_auditor,
        )

        brief_task_cfg = self.tasks_config["synthesize_controller_report"]
        brief_task = Task(
            description=brief_task_cfg["description"],
            expected_output=brief_task_cfg["expected_output"],
            agent=controller_briefer,
            context=[audit_task],
            output_pydantic=ComplianceAuditReport,
        )

        return Crew(
            agents=[contract_auditor, controller_briefer],
            tasks=[audit_task, brief_task],
            process=Process.sequential,
            verbose=False,
        )

    def kickoff(self, inputs: dict[str, Any]) -> tuple[ComplianceAuditReport, dict[str, Any]]:
        """Execute CrewAI ComplianceCrew against SubQ Savant and return structured report + usage."""
        logger.info(
            "ComplianceCrew kickoff start invoice=%s vendor=%s po=%s",
            inputs.get("invoice_number"),
            inputs.get("vendor_code"),
            inputs.get("po_number"),
        )
        crew = self.build_crew()
        result = crew.kickoff(inputs=inputs)
        usage: dict[str, Any] = {}
        if getattr(result, "token_usage", None) is not None:
            tu = result.token_usage
            usage = {
                "total_tokens": int(getattr(tu, "total_tokens", 0) or 0),
                "prompt_tokens": int(getattr(tu, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(tu, "completion_tokens", 0) or 0),
                "successful_requests": int(getattr(tu, "successful_requests", 0) or 0),
            }

        report: ComplianceAuditReport
        if getattr(result, "pydantic", None) is not None and isinstance(
            result.pydantic, ComplianceAuditReport
        ):
            report = result.pydantic
        elif isinstance(getattr(result, "json_dict", None), dict):
            report = ComplianceAuditReport.model_validate(result.json_dict)
        else:
            raw_str = str(getattr(result, "raw", "") or "")
            report = ComplianceAuditReport.model_validate_json(raw_str)

        logger.info(
            "ComplianceCrew complete recommended_outcome=%s risk_score=%d clauses=%s tokens=%s",
            report.recommended_outcome,
            report.risk_score,
            report.cited_contract_clauses,
            usage,
        )
        return report, usage
