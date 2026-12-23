"""Tests for Gemini Helium's final acceptance gate."""
import json
import unittest

from acceptance_gate import validate_final_acceptance


VERIFIED = {"file:src/feature.py": "artifact", "file:other.py": "artifact", "test:workflow-run-123": "test"}


CRITERIA = ["Every requested file is updated.", "All required tests pass."]


def decision(**overrides):
    payload = {
        "decision": "ACCEPT",
        "task_match": "PASS",
        "criteria_results": [
            {"criterion": CRITERIA[0], "status": "PASS", "evidence": {"kind": "artifact", "reference": "file:src/feature.py", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}},
            {"criterion": CRITERIA[1], "status": "PASS", "evidence": {"kind": "test", "reference": "test:workflow-run-123", "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}},
        ],
        "findings": [],
        "unresolved_blockers": [],
        "final_report": "All requested outcomes are verified.",
    }
    payload.update(overrides)
    return json.dumps(payload)


class FinalAcceptanceGateTests(unittest.TestCase):
    def test_accepts_complete_evidence_backed_decision(self):
        result = validate_final_acceptance(decision(), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)
        self.assertEqual(result["decision"], "ACCEPT")

    def test_rejects_accept_when_a_criterion_is_missing(self):
        payload = json.loads(decision())
        payload["criteria_results"].pop()
        with self.assertRaisesRegex(ValueError, "omitted acceptance criteria"):
            validate_final_acceptance(json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)

    def test_rejects_accept_without_evidence(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"]["reference"] = " "
        with self.assertRaisesRegex(ValueError, "structured evidence"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED
            )

    def test_rejects_accept_with_unresolved_findings(self):
        payload = json.loads(decision())
        payload["findings"] = ["The requested behavior is incomplete."]
        with self.assertRaisesRegex(ValueError, "review findings remain"):
            validate_final_acceptance(json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)

    def test_rejects_unknown_or_duplicate_criteria(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["criterion"] = "An unrelated criterion"
        with self.assertRaisesRegex(ValueError, "unknown acceptance criterion"):
            validate_final_acceptance(json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)
        payload = json.loads(decision())
        duplicate = payload["criteria_results"][0].copy()
        duplicate["evidence"] = {**duplicate["evidence"], "reference": "file:other.py"}
        payload["criteria_results"].append(duplicate)
        with self.assertRaisesRegex(ValueError, "duplicated an acceptance criterion"):
            validate_final_acceptance(json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)

    def test_revise_decision_can_return_actionable_findings(self):
        payload = json.loads(decision())
        payload.update({"decision": "REVISE", "findings": ["Fix the missing requirement."]})
        result = validate_final_acceptance(json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)
        self.assertEqual(result["decision"], "REVISE")

    def test_rejects_malformed_json_and_empty_plan(self):
        with self.assertRaisesRegex(ValueError, "valid JSON"):
            validate_final_acceptance("not json", CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)
        with self.assertRaisesRegex(ValueError, "no acceptance criteria"):
            validate_final_acceptance(decision(), [], expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED)



    def test_rejects_acceptance_evidence_from_a_different_head_sha(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"]["sha"] = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        with self.assertRaisesRegex(ValueError, "different HEAD SHA"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED
            )

    def test_rejects_unstructured_acceptance_evidence(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"] = "Tests passed."
        with self.assertRaisesRegex(ValueError, "structured evidence"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED
            )

    def test_rejects_invalid_evidence_sha(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"]["sha"] = "not-a-sha"
        with self.assertRaisesRegex(ValueError, "valid commit SHA"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA, expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", verified_evidence=VERIFIED
            )


    def test_rejects_missing_or_invalid_current_head_sha(self):
        with self.assertRaisesRegex(ValueError, "exact 40-character current HEAD SHA"):
            validate_final_acceptance(decision(), CRITERIA, expected_sha="short", verified_evidence=VERIFIED)

    def test_rejects_evidence_not_present_in_runtime_manifest(self):
        payload = json.loads(decision())
        payload["criteria_results"][0]["evidence"]["reference"] = "invented-commit-reference"
        with self.assertRaisesRegex(ValueError, "not backed by a verified runtime artifact"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA,
                expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                verified_evidence=VERIFIED,
            )

    def test_rejects_duplicate_evidence_references(self):
        payload = json.loads(decision())
        payload["criteria_results"][1]["evidence"] = payload["criteria_results"][0]["evidence"].copy()
        with self.assertRaisesRegex(ValueError, "duplicated an evidence reference"):
            validate_final_acceptance(
                json.dumps(payload), CRITERIA,
                expected_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                verified_evidence=VERIFIED,
            )

if __name__ == "__main__":
    unittest.main()
