"""Strict machine-checkable final acceptance contract for Gemini Helium."""
from __future__ import annotations

import json
import re
from typing import Any


FINAL_ACCEPTANCE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "decision": {"type": "STRING", "enum": ["ACCEPT", "REVISE"]},
        "task_match": {"type": "STRING", "enum": ["PASS", "FAIL"]},
        "criteria_results": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "criterion": {"type": "STRING"},
                    "status": {"type": "STRING", "enum": ["PASS", "FAIL"]},
                    "evidence": {
                        "type": "OBJECT",
                        "properties": {
                            "kind": {"type": "STRING", "enum": ["commit", "test", "review", "runtime", "artifact"]},
                            "reference": {"type": "STRING"},
                            "sha": {"type": "STRING"},
                        },
                        "required": ["kind", "reference", "sha"],
                    },
                },
                "required": ["criterion", "status", "evidence"],
            },
        },
        "findings": {"type": "ARRAY", "items": {"type": "STRING"}},
        "unresolved_blockers": {"type": "ARRAY", "items": {"type": "STRING"}},
        "final_report": {"type": "STRING"},
    },
    "required": [
        "decision", "task_match", "criteria_results", "findings",
        "unresolved_blockers", "final_report",
    ],
}


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).casefold()


def validate_final_acceptance(
    raw: str,
    acceptance_criteria: list[str],
    expected_sha: str,
    verified_evidence: dict[str, str],
) -> dict[str, Any]:
    """Reject malformed, incomplete, unsupported, or internally contradictory acceptance decisions."""
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", expected_sha):
        raise ValueError("Final acceptance requires the exact 40-character current HEAD SHA.")
    if not isinstance(verified_evidence, dict) or not verified_evidence:
        raise ValueError("Final acceptance requires a non-empty runtime evidence manifest.")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Final acceptance review returned an empty response.")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Final acceptance review did not return valid JSON.") from exc
    if not isinstance(result, dict):
        raise ValueError("Final acceptance decision must be a JSON object.")
    required = ("decision", "task_match", "criteria_results", "findings", "unresolved_blockers", "final_report")
    missing = [key for key in required if key not in result]
    if missing:
        raise ValueError("Final acceptance decision is missing: " + ", ".join(missing))
    if result["decision"] not in {"ACCEPT", "REVISE"}:
        raise ValueError("Final acceptance decision must be ACCEPT or REVISE.")
    if result["task_match"] not in {"PASS", "FAIL"}:
        raise ValueError("Final task-match verdict must be PASS or FAIL.")
    if not isinstance(result["criteria_results"], list):
        raise ValueError("criteria_results must be a list.")
    if not isinstance(result["findings"], list) or not all(isinstance(x, str) for x in result["findings"]):
        raise ValueError("findings must be a list of strings.")
    if not isinstance(result["unresolved_blockers"], list) or not all(isinstance(x, str) for x in result["unresolved_blockers"]):
        raise ValueError("unresolved_blockers must be a list of strings.")
    if not isinstance(result["final_report"], str) or not result["final_report"].strip():
        raise ValueError("final_report must be a non-empty string.")

    expected = {_normalize(item): item for item in acceptance_criteria}
    if not expected:
        raise ValueError("The approved plan contains no acceptance criteria.")
    observed: dict[str, dict[str, str]] = {}
    used_evidence: set[str] = set()
    for item in result["criteria_results"]:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("criterion", "status")):
            raise ValueError("Each criterion result requires string criterion and status fields.")
        evidence = item.get("evidence")
        if not isinstance(evidence, dict) or not all(
            isinstance(evidence.get(key), str) and evidence[key].strip()
            for key in ("kind", "reference", "sha")
        ):
            raise ValueError(
                "Each acceptance criterion requires structured evidence with kind, reference, and SHA."
            )
        if evidence["kind"] not in {"commit", "test", "review", "runtime", "artifact"}:
            raise ValueError("Acceptance evidence kind is not supported.")
        if not re.fullmatch(r"[0-9a-fA-F]{7,40}", evidence["sha"]):
            raise ValueError("Acceptance evidence must reference a valid commit SHA.")
        if evidence["sha"].lower() != expected_sha.lower():
            raise ValueError("Acceptance evidence refers to a different HEAD SHA.")
        reference = evidence["reference"].strip()
        if reference in used_evidence:
            raise ValueError("Final review duplicated an evidence reference: " + reference[:200])
        if verified_evidence.get(reference) != evidence["kind"]:
            raise ValueError("Acceptance evidence is not backed by a verified runtime artifact or audit record.")
        used_evidence.add(reference)
        key = _normalize(item["criterion"])
        if key not in expected:
            raise ValueError("Final review introduced an unknown acceptance criterion: " + item["criterion"][:200])
        if key in observed:
            raise ValueError("Final review duplicated an acceptance criterion: " + item["criterion"][:200])
        if item["status"] not in {"PASS", "FAIL"}:
            raise ValueError("Each criterion status must be PASS or FAIL.")
        observed[key] = item
    missing_criteria = [value for key, value in expected.items() if key not in observed]
    if missing_criteria:
        raise ValueError("Final review omitted acceptance criteria: " + "; ".join(missing_criteria))

    failures = [
        item["criterion"] for item in observed.values()
        if item["status"] != "PASS"
    ]
    if result["decision"] == "ACCEPT":
        if result["task_match"] != "PASS":
            raise ValueError("ACCEPT is invalid because task_match is not PASS.")
        if failures:
            raise ValueError("ACCEPT is invalid; failed or unsupported criteria: " + "; ".join(failures))
        if result["findings"]:
            raise ValueError("ACCEPT is invalid while review findings remain.")
        if result["unresolved_blockers"]:
            raise ValueError("ACCEPT is invalid while unresolved blockers remain.")
    return result
