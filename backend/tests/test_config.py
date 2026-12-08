from pathlib import Path
from decimal import Decimal

import pytest
from pydantic import ValidationError

from amoeba_api.core.config import Settings as ApiSettings


def test_copying_the_example_env_verbatim_still_boots():
    """`.env.example` ships optional variables blank; blank means "unset".

    A self-hoster's first move is to copy the example file. Before this, the
    blank `AMOEBA_AUTODRAFT_MAX_AMOUNT=` it ships stopped the app booting with
    "Input should be a valid decimal" — a setting nobody had chosen refusing to
    start the application.
    """
    settings = ApiSettings(
        environment="test",
        database_url="postgresql+asyncpg://unused",
        autodraft_max_amount="",
        reminder_max_per_run="",
    )

    assert settings.autodraft_max_amount == Decimal("1000")
    assert settings.reminder_max_per_run == 200


def test_the_example_env_file_itself_loads():
    """Every blank in `backend/.env.example` means "unset", including the ids.

    The test above passes blanks one by one; this loads the file a new install
    copies, so a blank added to it later cannot break the first command run.
    """
    example = Path(__file__).resolve().parents[1] / ".env.example"
    settings = ApiSettings(_env_file=example, environment="test")

    assert settings.uat_business_id is None
    assert settings.mcp_profile_id is None
    assert settings.mcp_business_id is None


def test_a_value_that_was_chosen_is_still_honoured():
    settings = ApiSettings(
        environment="test",
        database_url="postgresql+asyncpg://unused",
        autodraft_max_amount="250.50",
        reminder_max_per_run="5",
    )

    assert settings.autodraft_max_amount == Decimal("250.50")
    assert settings.reminder_max_per_run == 5


def test_a_nonsense_amount_is_still_refused():
    # Tolerating blank must not tolerate wrong: this one guards what a trusted
    # sender may have drafted without review.
    with pytest.raises(ValidationError):
        ApiSettings(
            environment="test",
            database_url="postgresql+asyncpg://unused",
            autodraft_max_amount="banana",
        )
