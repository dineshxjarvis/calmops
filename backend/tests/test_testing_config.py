import pytest
from sqlalchemy.engine import URL

from app.testing import validate_test_database_url


def _url(
	database: str,
	*,
	drivername: str = "postgresql+pg8000",
	username: str = "calmops_test_rw",
	host: str = "127.0.0.1",
	port: int = 5434,
) -> str:
	return URL.create(
		drivername=drivername,
		username=username,
		password="test-secret",
		host=host,
		port=port,
		database=database,
	).render_as_string(hide_password=False)


def test_test_database_configuration_accepts_only_candidate_test_targets() -> None:
	url, database = validate_test_database_url(_url("calmops_test"))
	assert database == "calmops_test"
	assert url.endswith("/calmops_test")

	disposable_url, disposable_name = validate_test_database_url(
		_url("calmops_test_run_0123456789ab"),
		allow_disposable=True,
	)
	assert disposable_name == "calmops_test_run_0123456789ab"
	assert disposable_url.endswith("/calmops_test_run_0123456789ab")


@pytest.mark.parametrize(
	("database", "drivername", "username", "host", "port", "allow_disposable"),
	[
		("calmops", "postgresql+pg8000", "calmops_test_rw", "127.0.0.1", 5434, False),
		(
			"calmops_test_run_not-hex",
			"postgresql+pg8000",
			"calmops_test_rw",
			"127.0.0.1",
			5434,
			True,
		),
		(
			"calmops_test_run_0123456789ab",
			"postgresql+pg8000",
			"calmops_test_rw",
			"127.0.0.1",
			5434,
			False,
		),
		("calmops_test", "postgresql+pg8000", "calmops_test_rw", "localhost", 5434, False),
		("calmops_test", "postgresql+pg8000", "calmops_test_rw", "127.0.0.1", 5432, False),
		("calmops_test", "postgresql+pg8000", "calmops", "127.0.0.1", 5434, False),
		("calmops_test", "postgresql", "calmops_test_rw", "127.0.0.1", 5434, False),
	],
)
def test_test_database_configuration_rejects_unapproved_targets(
	database: str,
	drivername: str,
	username: str,
	host: str,
	port: int,
	allow_disposable: bool,
) -> None:
	with pytest.raises(RuntimeError, match="Tests require"):
		validate_test_database_url(
			_url(
				database,
				drivername=drivername,
				username=username,
				host=host,
				port=port,
			),
			allow_disposable=allow_disposable,
		)
