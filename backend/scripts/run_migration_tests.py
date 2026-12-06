"""Run telemetry migration integration tests on a disposable candidate database."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from typing import Literal
from urllib.parse import quote

from dotenv import dotenv_values
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.tenant import DEFAULT_TENANT_ID
from app.services.telemetry_auth import provision_service_key, verifier


EXPECTED_SYSTEM_IDENTIFIER = "7712579221430718502"
EXPECTED_DATABASE_PATTERN = re.compile(
	r"calmops_test_run_[0-9a-f]{12}\Z",
	re.ASCII,
)
BASE_REVISION = "59ebb7a59cce"
TELEMETRY_REVISION = "9f3c6b7a1d20"
BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROVISIONER_CLI_FAILURE_CATEGORIES = frozenset(
	{
		"ACL_ACCESS_DENIED",
		"ACL_UNSAFE",
		"ACL_VERIFICATION_FAILED",
		"DATABASE_CONNECTION_FAILED",
		"DATABASE_PERMISSION_DENIED",
		"INVALID_CONFIGURATION",
		"INVALID_CREDENTIAL",
		"INVALID_SERVICE",
		"TOKEN_FILE_CREATION_FAILED",
		"UNEXPECTED_ERROR",
	}
)


def _provisioner_cli_failure_category(output: str) -> str:
	for line in output.splitlines():
		match = re.fullmatch(
			r"([A-Z_]+): Credential operation failed\.",
			line.strip(),
			re.ASCII,
		)
		if match is not None and match.group(1) in PROVISIONER_CLI_FAILURE_CATEGORIES:
			return match.group(1)
	return "UNEXPECTED_ERROR"


def _provisioner_cli_command(*arguments: str) -> list[str]:
	return [
		sys.executable,
		"-m",
		"scripts.provision_service_key",
		*arguments,
	]


def _assert_provisioner_cli_result(
	result: subprocess.CompletedProcess[str],
	operation: str,
) -> None:
	raw_output = result.stdout + "\n" + result.stderr
	token_exposed = re.search(
		r"co1\.[0-9a-f]{32}\.[0-9a-f]{64}",
		raw_output,
		re.ASCII,
	) is not None
	if token_exposed:
		raise RuntimeError(
			"Disposable credential CLI exposed a bearer token. "
			"Output withheld for security."
		)
	if result.returncode != 0:
		category = _provisioner_cli_failure_category(raw_output)
		raise RuntimeError(
			f"Disposable credential {operation} CLI failed "
			f"with exit code {result.returncode} "
			f"(sanitized category {category})."
		)


def _read_secret(path: Path) -> str:
	if not path.is_file():
		raise RuntimeError("A required protected database credential is missing.")
	value = path.read_text(encoding="utf-8").strip()
	if not value:
		raise RuntimeError("A required protected database credential is empty.")
	return value


def _role_directory() -> Path:
	local_app_data = os.environ.get("LOCALAPPDATA")
	if not local_app_data:
		raise RuntimeError("LOCALAPPDATA is required for protected credentials.")
	return Path(
		os.environ.get(
			"CALMOPS_CANDIDATE_CREDENTIAL_DIRECTORY",
			str(Path(local_app_data) / "CalmOps" / "candidate-role-secrets"),
		)
	)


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
	role_directory = _role_directory()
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
	else:
		applied_revision = "'3c8d9f4e6a10'"
		if sql.count(applied_revision) != 2:
			raise RuntimeError(
				"Telemetry readiness SQL no longer matches the expected "
				"permanent revision contract."
			)
		sql = sql.replace(
			applied_revision,
			f"'{TELEMETRY_REVISION}'",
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


def _create_disposable_provisioner(
	admin_url: URL,
	database_name: str,
	role_name: str,
	password: str,
) -> None:
	engine = create_engine(
		admin_url.set(database=database_name),
		pool_pre_ping=True,
	)
	quoted_role = engine.dialect.identifier_preparer.quote(role_name)
	quoted_password = "'" + password.replace("'", "''") + "'"
	try:
		_assert_connection_identity(
			engine,
			database_name,
			"calmops_glibc_admin",
		)
		with engine.begin() as connection:
			connection.exec_driver_sql(
				f"CREATE ROLE {quoted_role} LOGIN PASSWORD {quoted_password} "
				"NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
				"NOBYPASSRLS NOINHERIT"
			)
			connection.exec_driver_sql(
				f"GRANT CONNECT ON DATABASE "
				f"{_quote_database(engine, database_name)} TO {quoted_role}"
			)
			connection.exec_driver_sql(
				f"GRANT USAGE ON SCHEMA public TO {quoted_role}"
			)
			connection.exec_driver_sql(
				"GRANT EXECUTE ON FUNCTION "
				"public.calmops_provision_service_key("
				"uuid, text, uuid, text, timestamp with time zone) "
				f"TO {quoted_role}"
			)
			connection.exec_driver_sql(
				"GRANT EXECUTE ON FUNCTION "
				"public.calmops_revoke_service_key(uuid, text) "
				f"TO {quoted_role}"
			)
	finally:
		engine.dispose()


def _assert_disposable_provisioner_acl(
	admin_url: URL,
	database_name: str,
	role_name: str,
	role_url: URL,
	service_id: uuid.UUID,
) -> None:
	admin_engine = create_engine(
		admin_url.set(database=database_name),
		pool_pre_ping=True,
	)
	try:
		_assert_connection_identity(
			admin_engine,
			database_name,
			"calmops_glibc_admin",
		)
		with admin_engine.connect() as connection:
			role_attributes = connection.execute(
				text(
					"SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
					"rolreplication, rolbypassrls, rolinherit "
					"FROM pg_catalog.pg_roles WHERE rolname = :role_name"
				),
				{"role_name": role_name},
			).one()
			if role_attributes != (
				True,
				False,
				False,
				False,
				False,
				False,
				False,
			):
				raise RuntimeError(
					"Run-owned key provisioner attributes are too privileged."
				)
			membership_count = connection.execute(
				text(
					"SELECT count(*) FROM pg_catalog.pg_auth_members "
					"WHERE roleid = (SELECT oid FROM pg_catalog.pg_roles "
					"WHERE rolname = :role_name) "
					"OR member = (SELECT oid FROM pg_catalog.pg_roles "
					"WHERE rolname = :role_name) "
					"OR grantor = (SELECT oid FROM pg_catalog.pg_roles "
					"WHERE rolname = :role_name)"
				),
				{"role_name": role_name},
			).scalar_one()
			if membership_count != 0:
				raise RuntimeError(
					"Run-owned key provisioner has a role membership path."
				)
			privileges = connection.execute(
				text(
					"SELECT "
					"has_database_privilege(:role_name, current_database(), 'CONNECT'), "
					"has_database_privilege(:role_name, current_database(), 'CREATE'), "
					"has_database_privilege(:role_name, 'calmops', 'CONNECT'), "
					"has_database_privilege(:role_name, 'calmops_test', 'CONNECT'), "
					"has_database_privilege(:role_name, 'postgres', 'CONNECT'), "
					"has_schema_privilege(:role_name, 'public', 'USAGE'), "
					"has_schema_privilege(:role_name, 'public', 'CREATE'), "
					"has_table_privilege(:role_name, 'public.services', 'SELECT'), "
					"has_table_privilege(:role_name, 'public.services', 'UPDATE'), "
					"has_table_privilege(:role_name, 'public.service_api_keys', 'SELECT'), "
					"has_table_privilege(:role_name, 'public.service_api_keys', 'INSERT'), "
					"has_table_privilege(:role_name, 'public.service_api_keys', 'UPDATE'), "
					"has_table_privilege(:role_name, 'public.service_api_keys', 'DELETE'), "
					"has_table_privilege(:role_name, 'public.telemetry_events', 'INSERT'), "
					"has_table_privilege(:role_name, 'public.outbox_events', 'UPDATE'), "
					"has_function_privilege(:role_name, "
					"'public.calmops_provision_service_key(uuid,text,uuid,text,timestamptz)', "
					"'EXECUTE'), "
					"has_function_privilege(:role_name, "
					"'public.calmops_revoke_service_key(uuid,text)', 'EXECUTE')"
				),
				{"role_name": role_name},
			).one()
			if privileges != (
				True,
				False,
				False,
				False,
				False,
				True,
				False,
				False,
				False,
				False,
				False,
				False,
				False,
				False,
				False,
				True,
				True,
			):
				raise RuntimeError(
					"Run-owned key provisioner has unexpected database or table privileges."
				)
			functions = connection.execute(
				text(
					"SELECT proname, pg_catalog.pg_get_userbyid(proowner), "
					"prosecdef, proconfig, EXISTS ("
					"SELECT 1 FROM pg_catalog.aclexplode("
					"COALESCE(proacl, pg_catalog.acldefault('f', proowner))) acl "
					"WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE') "
					"FROM pg_catalog.pg_proc "
					"WHERE pronamespace = 'public'::regnamespace "
					"AND proname IN ("
					"'calmops_provision_service_key', "
					"'calmops_revoke_service_key') "
					"ORDER BY proname"
				)
			).all()
			if len(functions) != 2 or any(
				row[1] != "calmops_migrator"
				or not row[2]
				or "search_path=pg_catalog, pg_temp" not in (row[3] or ())
				or row[4]
				for row in functions
			):
				raise RuntimeError(
					"Provisioning functions are not safely owned or secured."
				)
			unauthorized_definer_count = connection.execute(
				text(
					"SELECT count(*) FROM pg_catalog.pg_proc AS function "
					"WHERE function.pronamespace = 'public'::regnamespace "
					"AND function.prosecdef "
					"AND function.proname NOT IN ("
					"'calmops_provision_service_key', "
					"'calmops_revoke_service_key') "
					"AND pg_catalog.has_function_privilege("
					":role_name, function.oid, 'EXECUTE')"
				),
				{"role_name": role_name},
			).scalar_one()
			if unauthorized_definer_count:
				raise RuntimeError(
					"Run-owned key provisioner can execute an unauthorized "
					"security-definer function."
				)
	finally:
		admin_engine.dispose()

	provisioner_engine = create_engine(role_url, pool_pre_ping=True)
	try:
		with provisioner_engine.connect() as connection:
			if connection.execute(
				text("SELECT current_database(), current_user")
			).one() != (database_name, role_name):
				raise RuntimeError(
					"Disposable provisioner connection identity is incorrect."
				)
		with provisioner_engine.connect() as connection:
			transaction = connection.begin()
			try:
				connection.exec_driver_sql("SET ROLE calmops_migrator")
			except SQLAlchemyError:
				pass
			else:
				raise RuntimeError(
					"Key provisioner unexpectedly has a SET ROLE path."
				)
			finally:
				transaction.rollback()
		denied_operations = (
			(
				"SELECT verifier_hash FROM public.service_api_keys "
				"WHERE public_key_id = :public_id",
				{"public_id": "f" * 32},
			),
			(
				"UPDATE public.services SET name = name WHERE id = :service_id",
				{"service_id": service_id},
			),
			(
				"UPDATE public.service_api_keys SET verifier_hash = :hash "
				"WHERE public_key_id = :public_id",
				{
					"hash": "sha256:" + "0" * 64,
					"public_id": "f" * 32,
				},
			),
			(
				"DELETE FROM public.service_api_keys "
				"WHERE public_key_id = :public_id",
				{"public_id": "f" * 32},
			),
			(
				"INSERT INTO public.service_api_keys "
				"(id, public_key_id, service_id, tenant_id, verifier_hash) "
				"VALUES (:id, :public_id, :service_id, :tenant_id, :hash)",
				{
					"id": uuid.uuid4(),
					"public_id": uuid.uuid4().hex,
					"service_id": service_id,
					"tenant_id": DEFAULT_TENANT_ID,
					"hash": "sha256:" + "0" * 64,
				},
			),
		)
		for statement, parameters in denied_operations:
			with provisioner_engine.connect() as connection:
				transaction = connection.begin()
				try:
					connection.execute(text(statement), parameters)
				except SQLAlchemyError:
					pass
				else:
					raise RuntimeError(
						"A prohibited direct key or service operation unexpectedly succeeded."
					)
				finally:
					transaction.rollback()
	finally:
		provisioner_engine.dispose()


def _seed_provisioning_service(
	migrator_url: URL,
) -> uuid.UUID:
	service_id = uuid.uuid4()
	engine = create_engine(migrator_url, pool_pre_ping=True)
	try:
		with engine.begin() as connection:
			tenant_id = connection.execute(
				text("SELECT id FROM public.tenants WHERE name = 'default'")
			).scalar_one()
			connection.execute(
				text(
					"INSERT INTO public.services "
					"(id, name, environment, is_active, tenant_id) "
					"VALUES (:id, :name, 'test', TRUE, :tenant_id)"
				),
				{
					"id": service_id,
					"name": f"key-provisioning-{uuid.uuid4()}",
					"tenant_id": tenant_id,
				},
			)
	finally:
		engine.dispose()
	return service_id


def _remove_provisioning_service(
	migrator_url: URL,
	service_id: uuid.UUID,
) -> None:
	engine = create_engine(migrator_url, pool_pre_ping=True)
	try:
		_assert_connection_identity(
			engine,
			migrator_url.database or "",
			"calmops_migrator",
		)
		with engine.begin() as connection:
			connection.execute(
				text(
					"DELETE FROM public.service_api_keys "
					"WHERE service_id = :service_id"
				),
				{"service_id": service_id},
			)
			deleted_service = connection.execute(
				text("DELETE FROM public.services WHERE id = :service_id"),
				{"service_id": service_id},
			)
			if deleted_service.rowcount != 1:
				raise RuntimeError(
					"Run-owned provisioning service cleanup was incomplete."
				)
	finally:
		engine.dispose()


def _run_disposable_provisioner_cli(
	role_url: URL,
	database_name: str,
	service_id: uuid.UUID,
	token_directory: Path,
	admin_url: URL,
	migrator_url: URL,
) -> None:
	suffix = database_name.removeprefix("calmops_test_run_")
	token_path = token_directory / f"r1-provisioner-{suffix}.token"
	failed_token_path = token_directory / f"r1-provisioner-failed-{suffix}.token"
	env = os.environ.copy()
	env["CALMOPS_KEY_PROVISIONER_DATABASE_URL"] = role_url.render_as_string(
		hide_password=False
	)
	env["CALMOPS_KEY_PROVISIONER_TEST_MODE"] = "1"
	def invoke(*arguments: str) -> subprocess.CompletedProcess[str]:
		return subprocess.run(
			_provisioner_cli_command(*arguments),
			cwd=BACKEND_ROOT,
			env=env,
			check=False,
			capture_output=True,
			text=True,
		)

	try:
		failed = invoke(
			"create",
			"--service-id",
			str(uuid.uuid4()),
			"--token-file",
			str(failed_token_path),
		)
		failed_output = failed.stdout + "\n" + failed.stderr
		failed_token_exposed = re.search(
			r"co1\.[0-9a-f]{32}\.[0-9a-f]{64}",
			failed_output,
			re.ASCII,
		) is not None
		if failed_token_exposed:
			raise RuntimeError(
				"Disposable credential CLI exposed a bearer token. "
				"Output withheld for security."
			)
		if failed.returncode == 0 or failed_token_path.exists():
			raise RuntimeError(
				"Provisioning CLI wrote a token for a nonexistent service."
			)
		failure_category = _provisioner_cli_failure_category(failed_output)
		if failure_category != "INVALID_SERVICE":
			raise RuntimeError(
				"Nonexistent-service CLI check failed for an unexpected "
				f"sanitized category ({failure_category})."
			)

		created = invoke(
			"create",
			"--service-id",
			str(service_id),
			"--token-file",
			str(token_path),
		)
		_assert_provisioner_cli_result(created, "creation")
		match = re.search(
			r"Credential ([0-9a-f]{32}) created;",
			created.stdout,
			re.ASCII,
		)
		if match is None or not token_path.is_file():
			raise RuntimeError(
				"Provisioning CLI did not create its protected token file."
			)
		public_id = match.group(1)
		token = token_path.read_text(encoding="utf-8").strip()
		token_match = re.fullmatch(
			r"co1\.([0-9a-f]{32})\.([0-9a-f]{64})",
			token,
			re.ASCII,
		)
		if token_match is None or token_match.group(1) != public_id:
			raise RuntimeError(
				"Provisioning CLI token file does not match its public key ID."
			)
		expected_verifier = verifier(token_match.group(2))
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			with migrator_engine.connect() as connection:
				credential = connection.execute(
					text(
						"SELECT id, service_id, verifier_hash, revoked_at "
						"FROM public.service_api_keys "
						"WHERE public_key_id = :public_id"
					),
					{"public_id": public_id},
				).one()
			if (
				credential[1] != service_id
				or credential[2] != expected_verifier
				or credential[3] is not None
			):
				raise RuntimeError(
					"Provisioned credential was not committed with its verifier."
				)
		finally:
			migrator_engine.dispose()

		revoked = invoke(
			"revoke",
			"--service-id",
			str(service_id),
			"--public-id",
			public_id,
		)
		_assert_provisioner_cli_result(revoked, "revocation")
		migrator_engine = create_engine(migrator_url, pool_pre_ping=True)
		try:
			with migrator_engine.connect() as connection:
				credential = connection.execute(
					text(
						"SELECT verifier_hash, revoked_at "
						"FROM public.service_api_keys "
						"WHERE public_key_id = :public_id"
					),
					{"public_id": public_id},
				).one()
		finally:
			migrator_engine.dispose()
		if credential[0] != expected_verifier or credential[1] is None:
			raise RuntimeError(
				"Revocation changed the verifier or did not persist."
			)
	finally:
		for path in (token_path, failed_token_path):
			if path.exists():
				path.unlink()

	_assert_disposable_provisioner_acl(
		admin_url,
		database_name,
		role_url.username or "",
		role_url,
		service_id,
	)
	print(
		"PASS: disposable key-provisioner role, security-definer ACLs, "
		"negative write checks, CLI create/revoke, and token-safe output."
	)


def _assert_provisioner_service_lock(
	role_url: URL,
	admin_url: URL,
	service_id: uuid.UUID,
) -> None:
	role_engine = create_engine(role_url, pool_pre_ping=True)
	admin_engine = create_engine(
		admin_url.set(database=role_url.database),
		pool_pre_ping=True,
	)
	try:
		with Session(role_engine) as session:
			with ThreadPoolExecutor(max_workers=1) as executor:
				with session.begin():
					provision_service_key(session, service_id)
					started = threading.Event()
					backend_pid: list[int] = []

					def update_service() -> int:
						with admin_engine.begin() as connection:
							connection.exec_driver_sql(
								"SET LOCAL lock_timeout = '8s'"
							)
							pid = connection.execute(
								text("SELECT pg_backend_pid()")
							).scalar_one()
							backend_pid.append(pid)
							started.set()
							connection.execute(
								text(
									"UPDATE public.services SET is_active = FALSE "
									"WHERE id = :service_id"
								),
								{"service_id": service_id},
							)
							return pid

					future = executor.submit(update_service)
					if not started.wait(timeout=5):
						raise RuntimeError(
							"Service-lock test writer did not start."
						)
					blocked = False
					deadline = time.monotonic() + 5
					while time.monotonic() < deadline:
						if future.done():
							break
						with admin_engine.connect() as connection:
							wait_event = connection.execute(
								text(
									"SELECT wait_event_type FROM "
									"pg_catalog.pg_stat_activity "
									"WHERE pid = :pid"
								),
								{"pid": backend_pid[0]},
							).scalar_one_or_none()
						if wait_event == "Lock":
							blocked = True
							break
						time.sleep(0.05)
					if not blocked:
						raise RuntimeError(
							"Service deactivation did not wait for the provisioning identity lock."
						)
				future.result(timeout=5)
	finally:
		role_engine.dispose()
		admin_engine.dispose()


def _drop_disposable_provisioner(
	admin_engine: Engine,
	role_name: str,
	created_by_this_run: bool,
) -> None:
	if not created_by_this_run:
		return
	quoted_role = admin_engine.dialect.identifier_preparer.quote(role_name)
	with admin_engine.begin() as connection:
		connection.exec_driver_sql(f"DROP ROLE {quoted_role}")
	with admin_engine.connect() as connection:
		remaining = connection.execute(
			text(
				"SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :role_name"
			),
			{"role_name": role_name},
		).scalar_one_or_none()
	if remaining is not None:
		raise RuntimeError("Run-owned key provisioner role remains after cleanup.")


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
	run_suffix = uuid.uuid4().hex[:12]
	database_name = f"calmops_test_run_{run_suffix}"
	provisioner_role = f"calmops_key_provisioner_run_{run_suffix}"
	provisioner_password = secrets.token_urlsafe(32)
	admin_url = _url("calmops_glibc_admin", admin_password, "postgres")
	migrator_url = _url("calmops_migrator", migrator_password, database_name)
	runtime_url = _url("calmops_app_rw", runtime_password, database_name)
	test_url = _url("calmops_test_rw", test_password, database_name)
	provisioner_url = _url(
		provisioner_role,
		provisioner_password,
		database_name,
	)
	redact_urls = (
		admin_url,
		migrator_url,
		runtime_url,
		test_url,
		provisioner_url,
	)
	admin_engine = create_engine(admin_url, pool_pre_ping=True)
	autocommit_engine = create_engine(
		admin_url,
		pool_pre_ping=True,
		isolation_level="AUTOCOMMIT",
	)
	created = False
	provisioner_created = False
	exit_code = 1
	preservation: dict[str, object] | None = None
	provisioner_token_directory = _role_directory()
	provisioner_token_paths = (
		provisioner_token_directory / f"r1-provisioner-{run_suffix}.token",
		provisioner_token_directory
		/ f"r1-provisioner-failed-{run_suffix}.token",
	)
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

		_create_disposable_provisioner(
			admin_url,
			database_name,
			provisioner_role,
			provisioner_password,
		)
		provisioner_created = True
		provisioning_service_id = _seed_provisioning_service(migrator_url)
		_run_disposable_provisioner_cli(
			provisioner_url,
			database_name,
			provisioning_service_id,
			provisioner_token_directory,
			admin_url,
			migrator_url,
		)
		_assert_provisioner_service_lock(
			provisioner_url,
			admin_url,
			provisioning_service_id,
		)
		_remove_provisioning_service(
			migrator_url,
			provisioning_service_id,
		)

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
		migration_test_env[
			"CALMOPS_MIGRATION_TEST_TELEMETRY_REVISION"
		] = TELEMETRY_REVISION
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
		for token_path in provisioner_token_paths:
			if token_path.exists():
				try:
					token_path.unlink()
				except OSError as error:
					print(
						"BLOCKED: run-owned provisioning token cleanup failed.",
						file=sys.stderr,
					)
					exit_code = 1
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
		try:
			_drop_disposable_provisioner(
				admin_engine,
				provisioner_role,
				provisioner_created,
			)
			if provisioner_created:
				print("PASS: run-owned key provisioner role removed.")
		except (SQLAlchemyError, RuntimeError) as error:
			print(
				f"BLOCKED: disposable provisioner cleanup failed: {error}",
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
