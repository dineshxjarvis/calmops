"""Run telemetry migration integration tests on a disposable candidate database."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
from typing import Literal
from urllib.parse import quote

from dotenv import dotenv_values
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import SQLAlchemyError


EXPECTED_SYSTEM_IDENTIFIER = "7712579221430718502"
EXPECTED_DATABASE_PATTERN = re.compile(
	r"calmops_test_run_[0-9a-f]{12}\Z",
	re.ASCII,
)
BASE_REVISION = "59ebb7a59cce"
TELEMETRY_REVISION = "3c8d9f4e6a10"
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _read_secret(path: Path) -> str:
	if not path.is_file():
		raise RuntimeError("A required protected database credential is missing.")
	value = path.read_text(encoding="utf-8").strip()
	if not value:
		raise RuntimeError("A required protected database credential is empty.")
	return value


def _credential_paths() -> tuple[Path, Path, Path, Path]:
	local_app_data = os.environ.get("LOCALAPPDATA")
	if not local_app_data:
		raise RuntimeError("LOCALAPPDATA is required for protected credentials.")
	root = Path(local_app_data) / "CalmOps"
	admin_path = Path(
		os.environ.get(
			"CALMOPS_GLIBC_PASSWORD_FILE",
			str(root / "candidate-secrets" / "timescale-glibc-password.txt"),
		)
	)
	role_directory = Path(
		os.environ.get(
			"CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY",
			str(root / "candidate-role-secrets"),
		)
	)
	return (
		admin_path,
		role_directory / "calmops_app_rw.txt",
		role_directory / "calmops_migrator.txt",
		root / "calmops-test.env",
	)


def _read_test_password(path: Path) -> str:
	if not path.is_file():
		raise RuntimeError("The protected test database configuration is missing.")
	raw_url = dotenv_values(path).get("DATABASE_URL")
	if not raw_url:
		raise RuntimeError("The protected test database URL is missing.")
	url = make_url(raw_url)
	if (
		url.drivername != "postgresql+pg8000"
		or url.username != "calmops_test_rw"
		or url.host != "127.0.0.1"
		or url.port != 5434
		or url.database != "calmops_test"
		or not url.password
	):
		raise RuntimeError(
			"The protected test database URL does not target the approved candidate test role."
		)
	return url.password


def _url(role: str, password: str, database: str) -> URL:
	return URL.create(
		"postgresql+pg8000",
		username=role,
		password=password,
		host="127.0.0.1",
		port=5434,
		database=database,
	)


def _quote_database(engine: Engine, database_name: str) -> str:
	if EXPECTED_DATABASE_PATTERN.fullmatch(database_name) is None:
		raise RuntimeError("Refusing an invalid disposable database identifier.")
	return engine.dialect.identifier_preparer.quote(database_name)


def _assert_candidate(engine: Engine) -> None:
	with engine.connect() as connection:
		identity = connection.execute(
			text(
				"SELECT system_identifier::text, current_database(), "
				"current_user, current_setting('server_version_num') "
				"FROM pg_control_system()"
			)
		).one()
	if (
		identity[0] != EXPECTED_SYSTEM_IDENTIFIER
		or identity[1] != "postgres"
		or identity[2] != "calmops_glibc_admin"
		or not identity[3].startswith("170012")
	):
		raise RuntimeError(
			"Database administrator connection is not the approved PostgreSQL 17.12 candidate."
		)


def _assert_connection_identity(
	engine: Engine,
	database_name: str,
	role_name: str,
) -> None:
	with engine.connect() as connection:
		identity = connection.execute(
			text("SELECT current_database(), current_user")
		).one()
	if identity != (database_name, role_name):
		raise RuntimeError(
			"Database connection identity does not match the run target."
		)


def _assert_revision(engine: Engine, expected_revision: str) -> None:
	with engine.connect() as connection:
		revision = connection.execute(
			text("SELECT version_num FROM public.alembic_version")
		).scalar_one_or_none()
	if revision != expected_revision:
		raise RuntimeError(
			f"Expected Alembic revision {expected_revision}, found {revision!r}."
		)


def _run_readiness_contract(engine: Engine, stage: Literal["Base", "Telemetry"]) -> None:
	_assert_connection_identity(
		engine,
		engine.url.database or "",
		"calmops_glibc_admin",
	)
	filename = (
		"verify-readiness.sql"
		if stage == "Base"
		else "verify-readiness-telemetry.sql"
	)
	sql_path = Path(__file__).resolve().parents[2] / "infrastructure" / "timescaledb" / filename
	sql = sql_path.read_text(encoding="utf-8")
	if stage == "Base":
		sql = "\n".join(
			line for line in sql.splitlines()
			if not line.startswith("\\")
		)
	try:
		with engine.connect() as connection:
			connection.exec_driver_sql(sql)
	except SQLAlchemyError as error:
		raise RuntimeError(
			f"{stage} readiness contract rejected the disposable schema: {error}"
		) from error
	print(f"PASS: actual {stage} readiness SQL passed on the disposable database.")


def _assert_roles(engine: Engine) -> None:
	with engine.connect() as connection:
		roles = {
			role_name: (is_superuser, can_login)
			for role_name, is_superuser, can_login in connection.execute(
				text(
					"SELECT rolname, rolsuper, rolcanlogin FROM pg_roles "
					"WHERE rolname IN "
					"('calmops_app_rw', 'calmops_migrator', "
					"'calmops_mcp_ro', 'calmops_test_rw')"
				)
			).all()
		}
	if set(roles) != {
		"calmops_app_rw",
		"calmops_migrator",
		"calmops_mcp_ro",
		"calmops_test_rw",
	}:
		raise RuntimeError("Required least-privilege candidate roles are missing.")
	if any(is_superuser or not can_login for is_superuser, can_login in roles.values()):
		raise RuntimeError(
			"A candidate application role has unexpected login or superuser privileges."
		)


def _assert_restricted_role_membership_detection(engine: Engine) -> None:
	role_suffix = uuid.uuid4().hex[:12]
	role_names = {
		role: f"calmops_readiness_{role}_{role_suffix}"
		for role in ("restricted", "intermediate", "member", "delegate")
	}
	role_pattern = re.compile(
		r"calmops_readiness_(?:restricted|intermediate|member|delegate)_[0-9a-f]{12}\Z",
		re.ASCII,
	)
	if any(role_pattern.fullmatch(name) is None for name in role_names.values()):
		raise RuntimeError("Refusing invalid temporary readiness role identifiers.")

	quoted_names = {
		role: engine.dialect.identifier_preparer.quote(name)
		for role, name in role_names.items()
	}
	with engine.connect() as connection:
		for role_name in role_names.values():
			if connection.execute(
				text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
				{"role_name": role_name},
			).scalar_one_or_none() is not None:
				raise RuntimeError(
					"Temporary readiness role name already exists; refusing reuse."
				)

	readiness_path = (
		Path(__file__).resolve().parents[2]
		/ "infrastructure"
		/ "timescaledb"
		/ "verify-readiness-telemetry.sql"
	)
	readiness_sql = readiness_path.read_text(encoding="utf-8")
	required_membership_checks = (
		"WITH RECURSIVE role_memberships(member_oid, granted_role_oid) AS",
		"ON membership.member = path.granted_role_oid",
		"OR path.member_oid = restricted.oid",
	)
	if any(check not in readiness_sql for check in required_membership_checks):
		raise RuntimeError(
			"Telemetry readiness SQL does not contain the tested membership checks."
		)

	role_membership_query = text(
		"""
		WITH RECURSIVE role_memberships(member_oid, granted_role_oid) AS (
			SELECT membership.member, membership.roleid
			FROM pg_auth_members AS membership
			UNION
			SELECT path.member_oid, membership.roleid
			FROM role_memberships AS path
			JOIN pg_auth_members AS membership
			  ON membership.member = path.granted_role_oid
		)
		SELECT EXISTS (
			SELECT 1
			FROM pg_roles AS restricted
			JOIN role_memberships AS path
			  ON path.granted_role_oid = restricted.oid
			  OR path.member_oid = restricted.oid
			WHERE restricted.rolname = :restricted_role
			  AND path.member_oid <> path.granted_role_oid
		)
		"""
	)
	created = False
	try:
		with engine.begin() as connection:
			for quoted_name in quoted_names.values():
				connection.exec_driver_sql(
					f"CREATE ROLE {quoted_name} NOLOGIN NOINHERIT"
				)
		created = True

		with engine.begin() as connection:
			if connection.execute(
				role_membership_query,
				{"restricted_role": role_names["restricted"]},
			).scalar_one():
				raise RuntimeError(
					"Membership readiness check rejected an isolated role without memberships."
				)

			connection.exec_driver_sql(
				f"GRANT {quoted_names['restricted']} TO "
				f"{quoted_names['intermediate']} WITH INHERIT FALSE, SET TRUE"
			)
			connection.exec_driver_sql(
				f"GRANT {quoted_names['intermediate']} TO "
				f"{quoted_names['member']} WITH INHERIT FALSE, SET TRUE"
			)
			connection.exec_driver_sql(
				f"GRANT {quoted_names['delegate']} TO "
				f"{quoted_names['restricted']} WITH INHERIT FALSE, SET TRUE"
			)

			membership_modes = connection.execute(
				text(
					"SELECT "
					"pg_has_role(:member, :restricted, 'MEMBER'), "
					"pg_has_role(:member, :restricted, 'USAGE'), "
					"pg_has_role(:member, :restricted, 'SET'), "
					"pg_has_role(:restricted, :delegate, 'MEMBER')"
				),
				{
					"member": role_names["member"],
					"restricted": role_names["restricted"],
					"delegate": role_names["delegate"],
				},
			).one()
			if membership_modes != (True, False, True, True):
				raise RuntimeError(
					"Temporary membership paths did not match the expected "
					"inheritance and SET ROLE behavior."
				)

			if not connection.execute(
				role_membership_query,
				{"restricted_role": role_names["restricted"]},
			).scalar_one():
				raise RuntimeError(
					"Membership readiness check missed an indirect or outgoing "
					"SET ROLE path."
				)
	finally:
		if created:
			with engine.begin() as connection:
				connection.exec_driver_sql(
					f"REVOKE {quoted_names['restricted']} FROM "
					f"{quoted_names['intermediate']}"
				)
				connection.exec_driver_sql(
					f"REVOKE {quoted_names['intermediate']} FROM "
					f"{quoted_names['member']}"
				)
				connection.exec_driver_sql(
					f"REVOKE {quoted_names['delegate']} FROM "
					f"{quoted_names['restricted']}"
				)
				for quoted_name in reversed(tuple(quoted_names.values())):
					connection.exec_driver_sql(
						f"DROP ROLE IF EXISTS {quoted_name}"
					)

			with engine.connect() as connection:
				remaining = [
					role_name
					for role_name in role_names.values()
					if connection.execute(
						text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
						{"role_name": role_name},
					).scalar_one_or_none()
					is not None
				]
			if remaining:
				raise RuntimeError(
					"Temporary readiness role cleanup failed."
				)
	print(
		"PASS: isolated temporary roles verified direct, indirect, "
		"outgoing and SET ROLE membership detection; roles removed."
	)


def _preservation_snapshot(admin_url: URL) -> dict[str, object]:
	snapshot: dict[str, object] = {}
	for database_name in ("calmops", "calmops_test"):
		engine = create_engine(
			admin_url.set(database=database_name),
			pool_pre_ping=True,
		)
		try:
			_assert_connection_identity(
				engine,
				database_name,
				"calmops_glibc_admin",
			)
			tables = sorted(inspect(engine).get_table_names(schema="public"))
			with engine.connect() as connection:
				revision = connection.execute(
					text("SELECT version_num FROM public.alembic_version")
				).scalar_one()
				extensions = tuple(
					connection.execute(
						text(
							"SELECT extname, extversion FROM pg_extension "
							"ORDER BY extname"
						)
					).all()
				)
				counts: dict[str, int] = {}
				for table_name in tables:
					quoted_table = engine.dialect.identifier_preparer.quote(
						table_name
					)
					counts[table_name] = connection.exec_driver_sql(
						f"SELECT count(*) FROM public.{quoted_table}"
					).scalar_one()
			snapshot[database_name] = {
				"revision": revision,
				"extensions": extensions,
				"counts": counts,
			}
		finally:
			engine.dispose()
	return snapshot


def _verify_preservation(
	admin_url: URL,
	expected: dict[str, object],
) -> None:
	actual = _preservation_snapshot(admin_url)
	if actual != expected:
		raise RuntimeError(
			"Development or permanent-test database state changed during the run."
		)
	print(f"PASS: development and permanent-test snapshots unchanged: {actual}")


def _run_alembic(
	command: Literal["upgrade", "downgrade"],
	revision: str,
	env: dict[str, str],
	migrator_url: URL,
) -> None:
	result = subprocess.run(
		[sys.executable, "-m", "alembic", command, revision],
		cwd=BACKEND_ROOT,
		env=env,
		check=False,
		capture_output=True,
		text=True,
	)
	output = result.stdout + result.stderr
	password = migrator_url.password or ""
	if password:
		output = output.replace(password, "<redacted>")
		output = output.replace(quote(password, safe=""), "<redacted>")
	output = output.replace(
		migrator_url.render_as_string(hide_password=False),
		migrator_url.render_as_string(hide_password=True),
	)
	if result.returncode:
		raise RuntimeError(
			f"Alembic {command} to {revision} failed with exit code "
			f"{result.returncode}:\n{output}"
		)
	if output.strip():
		print(output.rstrip())


def _seed_legacy_rows(
	engine: Engine,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
	database_name = engine.url.database or ""
	_assert_connection_identity(engine, database_name, "calmops_migrator")
	service_id = uuid.uuid4()
	incident_id = uuid.uuid4()
	evidence_id = uuid.uuid4()
	with engine.begin() as connection:
		connection.execute(
			text(
				"INSERT INTO public.services (id, name) "
				"VALUES (:id, 'migration-backfill-sentinel')"
			),
			{"id": service_id},
		)
		connection.execute(
			text(
				"INSERT INTO public.incidents (id, service_id, title) "
				"VALUES (:id, :service_id, 'migration backfill sentinel')"
			),
			{"id": incident_id, "service_id": service_id},
		)
		connection.execute(
			text(
				"INSERT INTO public.evidence "
				"(id, incident_id, evidence_type, source) "
				"VALUES (:id, :incident_id, 'migration-test', 'runner')"
			),
			{"id": evidence_id, "incident_id": incident_id},
		)
	return service_id, incident_id, evidence_id


def _assert_legacy_rows(
	engine: Engine,
	legacy_ids: tuple[uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
	service_id, incident_id, evidence_id = legacy_ids
	with engine.connect() as connection:
		counts = (
			connection.execute(
			text("SELECT count(*) FROM public.services WHERE id = :id"),
			{"id": service_id},
			).scalar_one(),
			connection.execute(
			text("SELECT count(*) FROM public.incidents WHERE id = :id"),
			{"id": incident_id},
			).scalar_one(),
			connection.execute(
			text("SELECT count(*) FROM public.evidence WHERE id = :id"),
			{"id": evidence_id},
			).scalar_one(),
		)
	if counts != (1, 1, 1):
		raise RuntimeError("Disposable migration changed the seeded legacy rows.")


def _assert_backfilled_tenant(engine: Engine, service_id: uuid.UUID) -> None:
	with engine.connect() as connection:
		tenant_id = connection.execute(
			text(
			"SELECT tenant_id::text FROM public.services WHERE id = :id"
			),
			{"id": service_id},
		).scalar_one_or_none()
	if tenant_id != "00000000-0000-4000-8000-000000000001":
		raise RuntimeError("Disposable migration did not backfill the default tenant.")


def _remove_legacy_rows(
	engine: Engine,
	legacy_ids: tuple[uuid.UUID, uuid.UUID, uuid.UUID],
) -> None:
	service_id, incident_id, evidence_id = legacy_ids
	with engine.begin() as connection:
		deleted = (
			connection.execute(
			text("DELETE FROM public.evidence WHERE id = :id"),
			{"id": evidence_id},
			).rowcount,
			connection.execute(
			text("DELETE FROM public.incidents WHERE id = :id"),
			{"id": incident_id},
			).rowcount,
			connection.execute(
			text("DELETE FROM public.services WHERE id = :id"),
			{"id": service_id},
			).rowcount,
		)
	if deleted != (1, 1, 1):
		raise RuntimeError("Could not remove exactly the run-owned sentinel rows.")


def _install_extension(admin_url: URL, database_name: str) -> None:
	engine = create_engine(admin_url.set(database=database_name), pool_pre_ping=True)
	try:
		_assert_connection_identity(
			engine,
			database_name,
			"calmops_glibc_admin",
		)
		with engine.begin() as connection:
			connection.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))
			version = connection.execute(
				text(
					"SELECT extversion FROM pg_extension "
					"WHERE extname = 'timescaledb'"
				)
			).scalar_one_or_none()
			if version != "2.32.1":
				raise RuntimeError("Disposable database has an unexpected TimescaleDB version.")
	finally:
		engine.dispose()


def _grant_runtime_access(admin_url: URL, database_name: str) -> None:
	engine = create_engine(admin_url.set(database=database_name), pool_pre_ping=True)
	try:
		_assert_connection_identity(
			engine,
			database_name,
			"calmops_glibc_admin",
		)
		with engine.begin() as connection:
			connection.execute(
				text(
					"REVOKE ALL ON SCHEMA public FROM PUBLIC, "
					"calmops_app_rw, calmops_mcp_ro, calmops_test_rw"
				)
			)
			connection.execute(text("ALTER SCHEMA public OWNER TO calmops_migrator"))
			connection.execute(
				text(
					"GRANT USAGE ON SCHEMA public "
					"TO calmops_app_rw, calmops_mcp_ro"
				)
			)
			connection.execute(
				text(
					"GRANT USAGE, CREATE ON SCHEMA public TO calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, "
					"calmops_app_rw, calmops_mcp_ro, calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, "
					"calmops_app_rw, calmops_mcp_ro, calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public "
					"TO calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public "
					"TO calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"GRANT SELECT, INSERT, UPDATE ON public.services "
					"TO calmops_app_rw"
				)
			)
			connection.execute(
				text(
					"GRANT SELECT, INSERT ON public.incidents, public.evidence "
					"TO calmops_app_rw"
				)
			)
			connection.execute(
				text(
					"GRANT SELECT ON public.alembic_version TO calmops_app_rw"
				)
			)
			if connection.execute(
				text(
					"SELECT to_regclass('public.tenants') IS NOT NULL"
				)
			).scalar_one():
				connection.execute(
					text(
						"GRANT SELECT ON public.tenants, public.service_api_keys "
						"TO calmops_app_rw"
					)
				)
				connection.execute(
					text(
						"GRANT SELECT, INSERT ON public.telemetry_event_keys, "
						"public.telemetry_events TO calmops_app_rw"
					)
				)
				connection.execute(
					text(
						"GRANT SELECT, INSERT, UPDATE ON public.outbox_events, "
						"public.stream_quarantine TO calmops_app_rw"
					)
				)
				connection.execute(
					text(
						"GRANT SELECT, INSERT ON public.outbox_attempts, "
						"public.processing_receipts TO calmops_app_rw"
					)
				)
			connection.execute(
				text(
					"GRANT SELECT ON public.services, public.incidents, "
					"public.evidence, public.alembic_version "
					"TO calmops_mcp_ro"
				)
			)
			if connection.execute(
				text(
					"SELECT to_regclass('public.tenants') IS NOT NULL"
				)
			).scalar_one():
				connection.execute(
					text(
						"GRANT SELECT ON public.tenants TO calmops_mcp_ro"
					)
				)
			connection.execute(
				text(
					"ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator "
					"IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC, "
					"calmops_app_rw, calmops_mcp_ro, calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator "
					"IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC, "
					"calmops_app_rw, calmops_mcp_ro, calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator "
					"IN SCHEMA public GRANT ALL ON TABLES TO calmops_test_rw"
				)
			)
			connection.execute(
				text(
					"ALTER DEFAULT PRIVILEGES FOR ROLE calmops_migrator "
					"IN SCHEMA public GRANT ALL ON SEQUENCES TO calmops_test_rw"
				)
			)
	finally:
		engine.dispose()


def _drop_disposable_database(
	admin_engine: Engine,
	autocommit_engine: Engine,
	database_name: str,
	created_by_this_run: bool,
	expected_owner: str = "calmops_migrator",
) -> None:
	if not created_by_this_run:
		return
	_assert_candidate(admin_engine)
	quoted_name = _quote_database(admin_engine, database_name)
	with admin_engine.connect() as connection:
		owner = connection.execute(
			text(
				"SELECT pg_get_userbyid(datdba) FROM pg_database "
				"WHERE datname = :database_name"
			),
			{"database_name": database_name},
		).scalar_one_or_none()
	if owner != expected_owner:
		raise RuntimeError(
			"Refusing disposable cleanup because the database owner changed."
		)
	with autocommit_engine.connect() as connection:
		connection.exec_driver_sql(f"DROP DATABASE {quoted_name} WITH (FORCE)")
	with admin_engine.connect() as connection:
		remaining = connection.execute(
			text("SELECT 1 FROM pg_database WHERE datname = :name"),
			{"name": database_name},
		).scalar_one_or_none()
	if remaining is not None:
		raise RuntimeError("Run-owned disposable database remains after cleanup.")


def _run_test_owned_readiness_probe(
	admin_url: URL,
	autocommit_engine: Engine,
	test_password: str,
) -> None:
	database_name = f"calmops_test_run_{uuid.uuid4().hex[:12]}"
	admin_engine = create_engine(admin_url, pool_pre_ping=True)
	profile_admin_engine: Engine | None = None
	test_engine: Engine | None = None
	created = False
	try:
		_assert_candidate(admin_engine)
		quoted_name = _quote_database(admin_engine, database_name)
		with admin_engine.connect() as connection:
			exists = connection.execute(
				text("SELECT 1 FROM pg_database WHERE datname = :name"),
				{"name": database_name},
			).scalar_one_or_none()
		if exists is not None:
			raise RuntimeError("Test-owned disposable database name already exists.")

		with autocommit_engine.connect() as connection:
			connection.exec_driver_sql(
				f"CREATE DATABASE {quoted_name} "
				"OWNER calmops_test_rw TEMPLATE template0"
			)
		created = True
		_assert_candidate(admin_engine)

		with admin_engine.begin() as connection:
			connection.execute(
				text(
					f"REVOKE ALL ON DATABASE {quoted_name} "
					"FROM PUBLIC, calmops_app_rw, calmops_migrator, "
					"calmops_mcp_ro"
				)
			)
			connection.execute(
				text(
					f"GRANT CONNECT ON DATABASE {quoted_name} "
					"TO calmops_test_rw"
				)
			)

		_install_extension(admin_url, database_name)
		profile_admin_url = admin_url.set(database=database_name)
		profile_admin_engine = create_engine(
			profile_admin_url,
			pool_pre_ping=True,
		)
		_assert_connection_identity(
			profile_admin_engine,
			database_name,
			"calmops_glibc_admin",
		)
		with profile_admin_engine.begin() as connection:
			connection.execute(
				text(
					"REVOKE ALL ON SCHEMA public FROM PUBLIC, "
					"calmops_app_rw, calmops_migrator, calmops_mcp_ro"
				)
			)
			connection.execute(
				text("ALTER SCHEMA public OWNER TO calmops_test_rw")
			)
			connection.execute(
				text(
					"GRANT USAGE, CREATE ON SCHEMA public "
					"TO calmops_test_rw"
				)
			)

		test_url = _url(
			"calmops_test_rw",
			test_password,
			database_name,
		)
		test_engine = create_engine(test_url, pool_pre_ping=True)
		_assert_connection_identity(
			test_engine,
			database_name,
			"calmops_test_rw",
		)
		with test_engine.connect() as connection:
			test_identity = connection.execute(
				text(
					"SELECT pg_get_userbyid(db.datdba), "
					"pg_get_userbyid(nsp.nspowner), "
					"has_database_privilege(current_user, current_database(), 'CONNECT'), "
					"has_schema_privilege(current_user, 'public', 'CREATE') "
					"FROM pg_database AS db "
					"CROSS JOIN pg_namespace AS nsp "
					"WHERE db.datname = current_database() "
					"AND nsp.nspname = 'public'"
				)
			).one()
		if test_identity != (
			"calmops_test_rw",
			"calmops_test_rw",
			True,
			True,
		):
			raise RuntimeError(
				"Test-owned disposable database privileges are incorrect."
			)

		migration_env = os.environ.copy()
		migration_env["MIGRATION_DATABASE_URL"] = test_url.render_as_string(
			hide_password=False
		)
		_assert_candidate(admin_engine)
		_assert_connection_identity(
			test_engine,
			database_name,
			"calmops_test_rw",
		)
		_run_alembic("upgrade", BASE_REVISION, migration_env, test_url)
		_assert_revision(test_engine, BASE_REVISION)
		_run_readiness_contract(profile_admin_engine, "Base")

		_assert_candidate(admin_engine)
		_assert_connection_identity(
			test_engine,
			database_name,
			"calmops_test_rw",
		)
		_run_alembic("upgrade", TELEMETRY_REVISION, migration_env, test_url)
		_assert_revision(test_engine, TELEMETRY_REVISION)
		_run_readiness_contract(profile_admin_engine, "Telemetry")
		print(
			"PASS: Telemetry readiness preserved test_rw ownership and "
			"application, migrator, and MCP role isolation."
		)
	finally:
		try:
			_drop_disposable_database(
				admin_engine,
				autocommit_engine,
				database_name,
				created,
				expected_owner="calmops_test_rw",
			)
			if created:
				print("PASS: test-owned disposable readiness database removed.")
		finally:
			if test_engine is not None:
				test_engine.dispose()
			if profile_admin_engine is not None:
				profile_admin_engine.dispose()
			admin_engine.dispose()


def _redact_output(output: str, urls: tuple[URL, ...]) -> str:
	for url in urls:
		password = url.password or ""
		if password:
			output = output.replace(password, "<redacted>")
			output = output.replace(quote(password, safe=""), "<redacted>")
		output = output.replace(
			url.render_as_string(hide_password=False),
			url.render_as_string(hide_password=True),
		)
	return output


def _run_pytest(
	label: str,
	arguments: tuple[str, ...],
	env: dict[str, str],
	urls: tuple[URL, ...],
) -> int:
	result = subprocess.run(
		[sys.executable, "-m", "pytest", *arguments],
		cwd=BACKEND_ROOT,
		env=env,
		check=False,
		capture_output=True,
		text=True,
	)
	output = _redact_output(result.stdout + result.stderr, urls)
	if output.strip():
		print(output.rstrip())
	print(f"{label} exit code: {result.returncode}")
	return result.returncode


def run() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument(
		"--execute",
		action="store_true",
		help="create, migrate, test and remove a run-unique candidate database",
	)
	args = parser.parse_args()
	if not args.execute:
		parser.error("pass --execute to run tests on a disposable candidate database")

	admin_path, runtime_path, migrator_path, test_path = _credential_paths()
	admin_password = _read_secret(admin_path)
	runtime_password = _read_secret(runtime_path)
	migrator_password = _read_secret(migrator_path)
	test_password = _read_test_password(test_path)
	database_name = f"calmops_test_run_{uuid.uuid4().hex[:12]}"
	admin_url = _url("calmops_glibc_admin", admin_password, "postgres")
	migrator_url = _url("calmops_migrator", migrator_password, database_name)
	runtime_url = _url("calmops_app_rw", runtime_password, database_name)
	test_url = _url("calmops_test_rw", test_password, database_name)
	redact_urls = (admin_url, migrator_url, runtime_url, test_url)
	admin_engine = create_engine(admin_url, pool_pre_ping=True)
	autocommit_engine = create_engine(
		admin_url,
		pool_pre_ping=True,
		isolation_level="AUTOCOMMIT",
	)
	created = False
	exit_code = 1
	preservation: dict[str, object] | None = None
	try:
		_assert_candidate(admin_engine)
		_assert_roles(admin_engine)
		_assert_restricted_role_membership_detection(admin_engine)
		preservation = _preservation_snapshot(admin_url)
		print(f"Preservation baseline: {preservation}")
		print(
			"Verified candidate system identifier "
			f"{EXPECTED_SYSTEM_IDENTIFIER}; disposable target {database_name}."
		)
		quoted_name = _quote_database(admin_engine, database_name)
		with admin_engine.connect() as connection:
			exists = connection.execute(
				text("SELECT 1 FROM pg_database WHERE datname = :name"),
				{"name": database_name},
			).scalar_one_or_none()
		if exists is not None:
			raise RuntimeError("Disposable database name already exists.")
		with autocommit_engine.connect() as connection:
			connection.exec_driver_sql(
				f"CREATE DATABASE {quoted_name} "
				"OWNER calmops_migrator TEMPLATE template0"
			)
		created = True
		_assert_candidate(admin_engine)
		with admin_engine.begin() as connection:
			connection.exec_driver_sql(
				f"REVOKE ALL ON DATABASE {quoted_name} FROM PUBLIC"
			)
			connection.exec_driver_sql(
				f"GRANT CONNECT ON DATABASE {quoted_name} "
				"TO calmops_migrator, calmops_app_rw, calmops_mcp_ro, "
				"calmops_test_rw"
			)
		_install_extension(admin_url, database_name)
		migration_env = os.environ.copy()
		migration_env["MIGRATION_DATABASE_URL"] = migrator_url.render_as_string(
			hide_password=False
		)
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_connection_identity(
				migrator_engine,
				database_name,
				"calmops_migrator",
			)
		finally:
			migrator_engine.dispose()
		_run_alembic("upgrade", BASE_REVISION, migration_env, migrator_url)
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_connection_identity(
				migrator_engine,
				database_name,
				"calmops_migrator",
			)
			_assert_revision(migrator_engine, BASE_REVISION)
			backfill_ids = _seed_legacy_rows(migrator_engine)
		finally:
			migrator_engine.dispose()
		_grant_runtime_access(admin_url, database_name)
		admin_disposable_engine = create_engine(
			admin_url.set(database=database_name),
			pool_pre_ping=True,
		)
		try:
			_run_readiness_contract(admin_disposable_engine, "Base")
		finally:
			admin_disposable_engine.dispose()
		_run_alembic("upgrade", TELEMETRY_REVISION, migration_env, migrator_url)
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_revision(migrator_engine, TELEMETRY_REVISION)
			_assert_legacy_rows(migrator_engine, backfill_ids)
			_assert_backfilled_tenant(migrator_engine, backfill_ids[0])
		finally:
			migrator_engine.dispose()

		_run_alembic("downgrade", BASE_REVISION, migration_env, migrator_url)
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_revision(migrator_engine, BASE_REVISION)
			_assert_legacy_rows(migrator_engine, backfill_ids)
		finally:
			migrator_engine.dispose()

		_run_alembic("upgrade", TELEMETRY_REVISION, migration_env, migrator_url)
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_revision(migrator_engine, TELEMETRY_REVISION)
			_assert_legacy_rows(migrator_engine, backfill_ids)
			_assert_backfilled_tenant(migrator_engine, backfill_ids[0])
			_remove_legacy_rows(migrator_engine, backfill_ids)
		finally:
			migrator_engine.dispose()
		_grant_runtime_access(admin_url, database_name)
		admin_disposable_engine = create_engine(
			admin_url.set(database=database_name),
			pool_pre_ping=True,
		)
		try:
			_run_readiness_contract(admin_disposable_engine, "Telemetry")
		finally:
			admin_disposable_engine.dispose()

		test_env = os.environ.copy()
		test_env["CALMOPS_TEST_DATABASE_URL"] = test_url.render_as_string(
			hide_password=False
		)
		test_env["CALMOPS_ALLOW_DISPOSABLE_TEST_DATABASE"] = "1"
		test_env["DATABASE_URL"] = test_url.render_as_string(
			hide_password=False
		)
		for variable in (
			"CALMOPS_MIGRATION_TEST_DATABASE_URL",
			"CALMOPS_MIGRATION_TEST_DATABASE_NAME",
			"CALMOPS_MIGRATION_TEST_RUNTIME_DATABASE_URL",
			"MIGRATION_DATABASE_URL",
		):
			test_env.pop(variable, None)

		test_engine = create_engine(test_url, pool_pre_ping=True)
		try:
			_assert_connection_identity(
				test_engine,
				database_name,
				"calmops_test_rw",
			)
		finally:
			test_engine.dispose()

		full_suite_exit = _run_pytest(
			"Full backend regression",
			("-q", "-ra"),
			test_env,
			redact_urls,
		)

		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			_assert_revision(migrator_engine, TELEMETRY_REVISION)
			_seed_legacy_rows(migrator_engine)
		finally:
			migrator_engine.dispose()
		migration_test_env = test_env.copy()
		migration_test_env["CALMOPS_MIGRATION_TEST_DATABASE_URL"] = (
			migrator_url.render_as_string(hide_password=False)
		)
		migration_test_env["CALMOPS_MIGRATION_TEST_DATABASE_NAME"] = database_name
		migration_test_env["CALMOPS_MIGRATION_TEST_RUNTIME_DATABASE_URL"] = (
			runtime_url.render_as_string(hide_password=False)
		)
		migration_test_env["CALMOPS_MIGRATION_TEST_ADMIN_DATABASE_URL"] = (
			admin_url.set(database=database_name).render_as_string(
				hide_password=False
			)
		)
		migration_suite_exit = _run_pytest(
			"Telemetry migration integration suite",
			("-q", "-ra", "tests/test_telemetry_persistence.py"),
			migration_test_env,
			redact_urls,
		)
		if full_suite_exit == 0 and migration_suite_exit == 0:
			_run_test_owned_readiness_probe(
				admin_url,
				autocommit_engine,
				test_password,
			)
		exit_code = 0 if full_suite_exit == 0 and migration_suite_exit == 0 else 1
	except (OSError, SQLAlchemyError, RuntimeError) as error:
		print(f"Migration test runner failed: {error}", file=sys.stderr)
		exit_code = 1
	finally:
		try:
			_drop_disposable_database(
				admin_engine,
				autocommit_engine,
				database_name,
				created,
			)
			if created:
				print("PASS: run-unique disposable migration database removed.")
		except (SQLAlchemyError, RuntimeError) as error:
			print(
				f"BLOCKED: disposable database cleanup failed: {error}",
				file=sys.stderr,
			)
			exit_code = 1
		if preservation is not None:
			try:
				_verify_preservation(admin_url, preservation)
			except (SQLAlchemyError, RuntimeError) as error:
				print(f"BLOCKED: preservation verification failed: {error}", file=sys.stderr)
				exit_code = 1
		autocommit_engine.dispose()
		admin_engine.dispose()
	return exit_code


if __name__ == "__main__":
	try:
		raise SystemExit(run())
	except (OSError, RuntimeError, SQLAlchemyError) as error:
		print(f"Migration test runner failed: {error}", file=sys.stderr)
		raise SystemExit(1) from error
