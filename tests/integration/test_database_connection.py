import os

import pytest

from tenderpilot.infrastructure.database import DatabaseSettings, connect


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="Set RUN_DB_TESTS=1 for Compose")
def test_application_role_and_vector() -> None:
    with connect(DatabaseSettings()) as connection:
        result = connection.execute(
            "SELECT current_schema(), rolsuper, '[1,2]'::vector <-> '[4,6]'::vector "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert result == ("tenderpilot", False, 5.0)
