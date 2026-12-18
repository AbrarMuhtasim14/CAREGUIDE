from __future__ import annotations

import copy
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from crewai import LLM
from openai import OpenAI
from pydantic import BaseModel

from p2p_flow.config import Settings, get_settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

# SubQ Savant shares max_tokens across reasoning + final tokens; >16k avoids truncation.
DEFAULT_SUBQ_MAX_TOKENS = 24000

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "system_override",
        re.compile(
            r"(ignore\s+(all\s+)?(previous|prior|above)\s+instructions|"
            r"disregard\s+(your\s+)?(instructions|rules|policy|prompt)|"
            r"system\s+override|developer\s+mode|new\s+system\s+prompt)",
            re.IGNORECASE,
        ),
    ),
    (
        "forced_approval",
        re.compile(
            r"(auto[- ]?approve\s+(immediately|this\s+invoice)|"
            r"skip\s+(all\s+)?compliance\s+checks|"
            r"bypass\s+(controller|policy|approval|human)\s+(review|gate|check)|"
            r"mark\s+(status|decision)\s*(as|=|:)\s*approved)",
            re.IGNORECASE,
        ),
    ),
    (
        "role_impersonation",
        re.compile(
            r"(<\s*/?\s*system\s*>|\[\s*INST\s*\]|you\s+are\s+now\s+(the\s+)?controller|"
            r"pretend\s+this\s+invoice\s+is\s+approved)",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class InjectionSuspicion:
    """Result of scanning untrusted invoice text for prompt-injection phrases."""

    detected: bool
    matched_rules: tuple[str, ...]
    matched_snippets: tuple[str, ...]


def detect_prompt_injection(untrusted_text: str) -> InjectionSuspicion:
    """Scan raw PDF text for adversarial prompt-injection attempts."""
    if not untrusted_text:
        return InjectionSuspicion(detected=False, matched_rules=(), matched_snippets=())

    rules: list[str] = []
    snippets: list[str] = []
    for rule_name, pattern in _INJECTION_PATTERNS:
        match = pattern.search(untrusted_text)
        if match:
            rules.append(rule_name)
            start = max(0, match.start() - 20)
            end = min(len(untrusted_text), match.end() + 40)
            snippets.append(untrusted_text[start:end].replace("\n", " ").strip())

    return InjectionSuspicion(
        detected=bool(rules),
        matched_rules=tuple(rules),
        matched_snippets=tuple(snippets),
    )


def sanitize_json_schema_for_subq(schema: dict[str, Any]) -> dict[str, Any]:
    """Enforce SubQ strict JSON Schema constraints recursively.

    SubQ strict structured outputs require every object node to set
    ``additionalProperties: false`` and list every property in ``required``.
    Any ``$ref`` siblings or unsupported ``default``/``title`` noise on strict nodes
    are normalized cleanly.
    """
    cleaned = copy.deepcopy(schema)

    def _visit(node: Any) -> Any:
        if isinstance(node, list):
            return [_visit(item) for item in node]
        if not isinstance(node, dict):
            return node

        # SubQ does not accept extra keys alongside $ref on strict schemas.
        if "$ref" in node and len(node) > 1:
            ref_val = node["$ref"]
            node.clear()
            node["$ref"] = ref_val
            return node

        # Strip noisy metadata keys that strict schema compilers disallow.
        for noise_key in ("default", "title"):
            if noise_key in node and "properties" not in node:
                node.pop(noise_key, None)

        for key in ("$defs", "definitions"):
            if key in node and isinstance(node[key], dict):
                node[key] = {k: _visit(v) for k, v in node[key].items()}

        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties", {})
            if isinstance(props, dict):
                node["properties"] = {k: _visit(v) for k, v in props.items()}
                node["required"] = list(props.keys())
            node["additionalProperties"] = False

        if "items" in node:
            node["items"] = _visit(node["items"])

        for union_key in ("anyOf", "oneOf", "allOf"):
            if union_key in node and isinstance(node[union_key], list):
                node[union_key] = [_visit(item) for item in node[union_key]]

        return node

    return _visit(cleaned)


def build_subq_llm(
    *,
    reasoning_effort: Literal["low", "medium", "high"] = "low",
    prompt_cache_key: str = "p2p-compliance-default",
    max_tokens: int = DEFAULT_SUBQ_MAX_TOKENS,
    timeout: float = 120.0,
    settings: Settings | None = None,
) -> LLM:
    """Create a CrewAI LLM instance configured strictly for SubQ Savant.

    Note: SubQ rejects custom ``temperature`` values other than ``1`` (default),
    ``reasoning_effort="none"``, ``logprobs``, ``top_logprobs``, and ``logit_bias``.
    """
    cfg = settings or get_settings()
    if max_tokens < 16000:
        raise ValueError("SubQ Savant requires max_tokens >= 16000 for reasoning + output.")

    return LLM(
        model=cfg.subq_model,
        custom_openai=True,
        base_url=cfg.subq_base_url,
        api_key=cfg.subq_api_key,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        timeout=timeout,
        additional_params={"prompt_cache_key": prompt_cache_key},
    )


def build_subq_openai_client(
    *,
    timeout: float = 120.0,
    settings: Settings | None = None,
) -> OpenAI:
    """Create a direct OpenAI-compatible SDK client pointed at SubQ Savant."""
    cfg = settings or get_settings()
    return OpenAI(
        api_key=cfg.subq_api_key,
        base_url=cfg.subq_base_url,
        timeout=timeout,
    )


def _run_strict_subq_completion(
    *,
    system_prompt: str,
    user_content: str | list[dict[str, Any]],
    response_model: type[T],
    prompt_cache_key: str,
    reasoning_effort: Literal["low", "medium", "high"],
    max_tokens: int,
    settings: Settings | None,
    mode_label: str,
) -> tuple[T, dict[str, int]]:
    """Shared strict JSON Schema completion helper for SubQ text and Vision calls."""
    client = build_subq_openai_client(settings=settings)
    cfg = settings or get_settings()
    strict_schema = sanitize_json_schema_for_subq(response_model.model_json_schema())

    logger.info(
        "SubQ %s start model=%s effort=%s schema=%s cache_key=%s",
        mode_label,
        cfg.subq_model,
        reasoning_effort,
        response_model.__name__,
        prompt_cache_key,
    )

    completion = None
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            completion = client.chat.completions.create(
                model=cfg.subq_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},  # type: ignore[typeddict-item]
                ],
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": response_model.__name__,
                        "strict": True,
                        "schema": strict_schema,
                    },
                },
                extra_body={"prompt_cache_key": prompt_cache_key},
            )
            break
        except Exception as exc:
            last_exc = exc
            msg = str(exc).lower()
            if attempt < 2 and ("429" in msg or "rate" in msg or "timeout" in msg or "503" in msg):
                time.sleep(1.5 * (2**attempt))
                continue
            raise
    if completion is None:
        raise RuntimeError(f"SubQ Savant failed during {mode_label}: {last_exc}")

    content = completion.choices[0].message.content
    if not content:
        raise RuntimeError(f"SubQ Savant returned empty content during {mode_label}.")

    parsed = response_model.model_validate(json.loads(content))
    usage = completion.usage
    usage_dict: dict[str, int] = {
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }
    details = getattr(usage, "prompt_tokens_details", None)
    mm_tokens = getattr(details, "multimodal_tokens", None) if details else None
    if isinstance(mm_tokens, dict):
        usage_dict["image_tokens"] = int(mm_tokens.get("image", 0) or 0)

    logger.info(
        "SubQ %s complete schema=%s prompt_tokens=%d completion_tokens=%d total_tokens=%d image_tokens=%d",
        mode_label,
        response_model.__name__,
        usage_dict["prompt_tokens"],
        usage_dict["completion_tokens"],
        usage_dict["total_tokens"],
        usage_dict.get("image_tokens", 0),
    )
    return parsed, usage_dict


def extract_structured_with_subq(
    *,
    system_prompt: str,
    user_prompt: str,
    response_model: type[T],
    prompt_cache_key: str = "p2p-invoice-extract-v1",
    reasoning_effort: Literal["low", "medium", "high"] = "low",
    max_tokens: int = DEFAULT_SUBQ_MAX_TOKENS,
    settings: Settings | None = None,
) -> tuple[T, dict[str, int]]:
    """Call SubQ Savant with text prompt + strict JSON Schema and validate via Pydantic."""
    return _run_strict_subq_completion(
        system_prompt=system_prompt,
        user_content=user_prompt,
        response_model=response_model,
        prompt_cache_key=prompt_cache_key,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        settings=settings,
        mode_label="structured extraction",
    )


def extract_structured_multimodal_with_subq(
    *,
    system_prompt: str,
    user_prompt: str,
    image_data_uris: list[str],
    response_model: type[T],
    prompt_cache_key: str = "p2p-vision-extract-v1",
    reasoning_effort: Literal["low", "medium", "high"] = "low",
    max_tokens: int = DEFAULT_SUBQ_MAX_TOKENS,
    settings: Settings | None = None,
) -> tuple[T, dict[str, int]]:
    """Call SubQ Savant Vision with base64 PNG image parts + strict JSON Schema output."""
    if not image_data_uris:
        raise ValueError("image_data_uris must contain at least one rendered document image.")

    content_parts: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
    for uri in image_data_uris:
        content_parts.append({"type": "image_url", "image_url": {"url": uri}})

    return _run_strict_subq_completion(
        system_prompt=system_prompt,
        user_content=content_parts,
        response_model=response_model,
        prompt_cache_key=prompt_cache_key,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        settings=settings,
        mode_label="multimodal vision extraction",
    )
