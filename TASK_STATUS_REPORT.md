# Task Status Report: Isolated Micro-Feature & Test (`text_badge.py`)

## Objective
Implement `scripts/agent/text_badge.py` and `scripts/agent/test_text_badge.py`, execute the unittest, publish a Draft PR, and provide status reports without touching existing or protected files.

## Files Created
1. `scripts/agent/text_badge.py`: Defines `format_badge(label: str = "ready") -> str`.
2. `scripts/agent/test_text_badge.py`: Unittests verifying:
   - `format_badge("  OK  ") == "[ok]"`
   - `format_badge("") == "[ready]"`
   - `format_badge("   ") == "[ready]"`
3. `TASK_STATUS_REPORT.md`
4. `task_status.json`

## Test Evidence
- **TEST_VERDICT:** PASS
- **TESTED_SHA:** 7afe4716bd552759b63fd831f6d4109db52f2dac
- **Execution Method:** unittest via local python run (`python3 -m unittest scripts/agent/test_text_badge.py`)

## Constraints Compliance
- No existing files modified.
- No protected paths (`.github/`, `config.py`) touched.
- Lightest route / minimal consumption approach followed.
- Draft PR created.
