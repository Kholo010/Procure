import pytest


@pytest.fixture(autouse=True)
def isolated_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ignore local demo settings unless a test explicitly requests the demo workspace."""
    monkeypatch.setenv("TENDERPILOT_DEMO", "false")
    monkeypatch.setenv("TENDER_SOURCE", "catalogue")
