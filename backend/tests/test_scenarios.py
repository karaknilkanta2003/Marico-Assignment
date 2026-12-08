"""CS01-CS19 from the workbook, plus language, surprise and silence scenarios (app/scenarios.py).

Mock agent: always runs, free. Gemini text agent: opt-in, uses your free AI Studio quota:
    set RUN_GEMINI_SCENARIOS=1   (and GEMINI_API_KEY + GEMINI_TEXT_MODEL in backend/.env)
"""
import os

import pytest

from app import config
from app.scenarios import SCENARIOS, SHEET_IDS, run_scenario, sheet_ids_in_data

GEMINI = os.getenv("RUN_GEMINI_SCENARIOS") == "1" and bool(config.GEMINI_API_KEY and config.GEMINI_TEXT_MODEL)


def _explain(result) -> str:
    failed = [f"{label} {detail}".strip() for label, ok, detail in result.checks if not ok]
    lines = [f"{t['role']}: {t['text']}" for t in result.transcript]
    return "\n".join([result.error or "", *failed, "--- transcript ---", *lines])


def test_every_sheet_scenario_is_covered(loaded):
    in_data = sheet_ids_in_data(loaded.db_path)
    ours = {s.id for s in SCENARIOS}
    assert in_data == SHEET_IDS
    assert set(in_data) <= ours


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_scenario_mock(scenario, loaded, tmp_path):
    result = run_scenario(scenario, loaded.db_path, "mock", tmp_path)
    assert result.passed, _explain(result)


@pytest.mark.skipif(not GEMINI, reason="Set RUN_GEMINI_SCENARIOS=1 with a Gemini key to run with Gemini")
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_scenario_gemini(scenario, loaded, tmp_path):
    result = run_scenario(scenario, loaded.db_path, "gemini", tmp_path)
    assert result.passed, _explain(result)
