"""Shared validation for isolated PostgreSQL test targets."""

import os
import re
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url


_DISPOSABLE_DATABASE_NAME = re.compile(
	r"calmops_test_run_[0-9a-f]{12}\Z",
	re.ASCII,
)


def validate_test_database_url(
	url: str,
	*,
	allow_disposable: bool = False,
) -> tuple[str, str]:
	parsed_url = make_url(url)
	database = parsed_url.database or ""
	is_disposable = (
		allow_disposable
		and _DISPOSABLE_DATABASE_NAME.fullmatch(database) is not None
	)
	expected_database = database if is_disposable else "calmops_test"
	if (
		parsed_url.drivername != "postgresql+pg8000"
		or parsed_url.host != "127.0.0.1"
		or parsed_url.port != 5434
		or parsed_url.database != expected_database
		or parsed_url.username != "calmops_test_rw"
	):
		raise RuntimeError(
			"Tests require calmops_test_rw on candidate calmops_test or an "
			"explicitly enabled run-unique disposable test database."
		)
	return url, expected_database


def load_test_database_url() -> tuple[str, str]:
	url = os.environ.get("CALMOPS_TEST_DATABASE_URL")
	if not url:
		local_app_data = os.environ.get("LOCALAPPDATA")
		if not local_app_data:
			raise RuntimeError(
				"Set CALMOPS_TEST_DATABASE_URL or LOCALAPPDATA to the test URL file."
			)
		env_path = Path(local_app_data) / "CalmOps" / "calmops-test.env"
		url = dotenv_values(env_path).get("DATABASE_URL")
	if not url:
		raise RuntimeError("The isolated test DATABASE_URL is not configured.")
	return validate_test_database_url(
		url,
		allow_disposable=(
			os.environ.get("CALMOPS_ALLOW_DISPOSABLE_TEST_DATABASE") == "1"
		),
	)
