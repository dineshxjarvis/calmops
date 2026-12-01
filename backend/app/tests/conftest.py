import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.testing import load_test_database_url


TEST_DATABASE_URL, TEST_DATABASE_NAME = load_test_database_url()
os.environ["CALMOPS_TEST_DATABASE_URL"] = TEST_DATABASE_URL
os.environ["CALMOPS_TEST_DATABASE_NAME"] = TEST_DATABASE_NAME
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from app.core.database import engine, get_db
from app.main import app

if (
	engine.url.drivername != "postgresql+pg8000"
	or 	engine.url.database != TEST_DATABASE_NAME
	or engine.url.username != "calmops_test_rw"
):
	raise RuntimeError("The application engine is not bound to the isolated test database")

engine.echo = False


@pytest.fixture
def db_session() -> Iterator[Session]:
	connection = engine.connect()
	transaction = connection.begin()
	try:
		database, role = connection.execute(
			text("SELECT current_database(), current_user")
		).one()
		if (
			database,
			role,
		) != (
			TEST_DATABASE_NAME,
			"calmops_test_rw",
		):
			raise RuntimeError(
				"Refusing test writes outside the validated isolated database"
			)

		session = Session(
			bind=connection,
			join_transaction_mode="create_savepoint",
		)
		try:
			yield session
		finally:
			session.close()
	finally:
		if transaction.is_active:
			transaction.rollback()
		connection.close()


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
	def override_get_db() -> Iterator[Session]:
		try:
			yield db_session
		finally:
			db_session.rollback()

	app.dependency_overrides[get_db] = override_get_db
	try:
		with TestClient(app) as test_client:
			yield test_client
	finally:
		app.dependency_overrides.pop(get_db, None)
