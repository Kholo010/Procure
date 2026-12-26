from pathlib import Path

import pytest
from pydantic import ValidationError

from tenderpilot.infrastructure.database import DatabaseSettings


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("DB_HOST", "DB_PORT", "DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)


def test_dotenv_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("DB_PASSWORD=example-only\nDB_PORT=5433\nPOSTGRES_PASSWORD=unused\n")
    monkeypatch.setenv("DB_PORT", "5434")
    settings = DatabaseSettings()
    assert settings.host == "127.0.0.1"
    assert settings.port == 5434
    assert settings.password.get_secret_value() == "example-only"
    assert "example-only" not in repr(settings)
    assert "example-only" not in settings.model_dump_json()


@pytest.mark.parametrize("value", [None, "", "DB_PASSWORD=example-only\nDB_PORT=65536"])
def test_invalid_configuration(value: str | None) -> None:
    if value is not None:
        Path(".env").write_text(value or "DB_PASSWORD=")
    with pytest.raises(ValidationError) as error:
        DatabaseSettings()
    assert "example-only" not in str(error.value)
