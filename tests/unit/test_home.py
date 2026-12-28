from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest


def test_home_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUSINESS_ID", "")
    page = AppTest.from_file(str(Path(__file__).resolve().parents[2] / "app/Home.py")).run(
        timeout=15
    )
    assert not page.exception
    assert page.error
    assert len(page.get("page_link")) == 7
