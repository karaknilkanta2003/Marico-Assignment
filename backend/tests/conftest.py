import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app import config  # noqa: E402
from app.data_loader import load  # noqa: E402
from app.db import get_connection  # noqa: E402


@pytest.fixture(scope="session")
def loaded(tmp_path_factory):
    """Load the real workbook into a throwaway database."""
    tmp = tmp_path_factory.mktemp("db")
    result = load(config.EXCEL_PATH, tmp / "test.db", reset=True, write_report=True,
                  report_path=tmp / "data_assumptions.md")
    return result


@pytest.fixture()
def conn(loaded):
    c = get_connection(loaded.db_path)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _outputs_to_tmp(tmp_path, monkeypatch):
    """JSON outputs go to a per-test folder, never to backend/outputs."""
    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path / "outputs")
    return tmp_path / "outputs"
