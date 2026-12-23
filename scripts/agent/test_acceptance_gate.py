"""Tests for Gemini Helium's final acceptance gate."""
import json
import unittest

from acceptance_gate import validate_final_acceptance


CRITERIA = ["Every requested file is updated.", "All required tests pass."]


def decision(**overrides):
    payload = {
        "decision": "ACCEPT",
        "task_match": "PASS",
        "criteria_results": [
            {"criterion": CRITERIA[0], "status": "PASS", "evidence": "Diff confirms the requested file changes."},
            {"criterion": CRITERIA[1], "status": "PASS", "evidence": "Test run 123 reports all tests passed."},
        ],
        "findings": [],
        "unresolved_blockers": [],
        "final_report": "All requested outcomes are verified.",
    }
    payload.update(overrides)
    return json.dumps(payload)


class FinalAcceptanceGateTests(unittest.TestCase):
    def test_accepts_complete_evidence_backed_decision(self):
        result = validate_final_acceptance(decision(), CRITERIA)
        self.assertEqual(result["decision"], "ACCEPT")

    def test_rejects_accept_when_a_criterion_is_missing(self):
        payload = json.loads(decision())
        payload["criteria_results"].pop()
        with self.assertRaisesRegex(ValueError, "omitted acceptance criteria"):
            validate_final_acceptance(json.dumps(payload), CRITERIA)

    def test_rejects_accept_without_evidence(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"] = "  "
        with self.assertRaisesRegex(ValueError, "failed or unsupported criteria"):
            validate_final_acceptance(json.dumps(payload), CRITERIA)

    def test_rejects_accept_with_unresolved_findings(self):
        payload = json.loads(decision())
        payload["findings"] = ["The requested behavior is incomplete."]
        with self.assertRaisesRegex(ValueError, "review findings remain"):
            validate_final_acceptance(json.dumps(payload), CRITERIA)

    def test_rejects_unknown_or_duplicate_criteria(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["criterion"] = "An unrelated criterion"
        with self.assertRaisesRegex(ValueError, "unknown acceptance criterion"):
            validate_final_acceptance(json.dumps(payload), CRITERIA)
        payload = json.loads(decision())
        payload["criteria_results"].append(payload["criteria_results"][0])
        with self.assertRaisesRegex(ValueError, "duplicated an acceptance criterion"):
            validate_final_acceptance(json.dumps(payload), CRITERIA)

    def test_revise_decision_can_return_actionable_findings(self):
        payload = json.loads(decision())
        payload.update({"decision": "REVISE", "findings": ["Fix the missing requirement."]})
        result = validate_final_acceptance(json.dumps(payload), CRITERIA)
        self.assertEqual(result["decision"], "REVISE")

    def test_rejects_malformed_json_and_empty_plan(self):
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            validate_final_acceptance("not json", CRITERIA)
        with self.assertRaisesRegex(ValueError, "no acceptance criteria"):
            validate_final_acceptance(decision(), [])


if __name__ == "__main__":
    unittest.main()
