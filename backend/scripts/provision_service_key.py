"""Operator-only service credential provisioning and revocation CLI."""

import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.services.telemetry_auth import (
	CredentialProvisioningError,
	provision_service_key,
	revoke_service_key,
)

_RUN_ID = re.compile(r"[0-9a-f]{12}\Z", re.ASCII)
_FAILURE_CATEGORIES = frozenset(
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


class ProvisioningCLIError(Exception):
	def __init__(self, category: str) -> None:
		if category not in _FAILURE_CATEGORIES:
			raise ValueError("Unsupported provisioning failure category.")
		self.category = category
		super().__init__(category)


def _database_failure_category(error: SQLAlchemyError) -> str:
	original = getattr(error, "orig", None)
	sqlstate = getattr(original, "sqlstate", None) or getattr(
		original,
		"pgcode",
		None,
	)
	if sqlstate is None:
		arguments = getattr(original, "args", ())
		if arguments and isinstance(arguments[0], dict):
			sqlstate = arguments[0].get("C")
	if sqlstate == "42501":
		return "DATABASE_PERMISSION_DENIED"
	if (
		isinstance(error, (InterfaceError, OperationalError))
		or (isinstance(sqlstate, str) and sqlstate.startswith("08"))
		or sqlstate == "28P01"
	):
		return "DATABASE_CONNECTION_FAILED"
	return "UNEXPECTED_ERROR"


def _database_url() -> URL:
	raw_url = os.environ.get("CALMOPS_KEY_PROVISIONER_DATABASE_URL")
	if not raw_url:
		raise ProvisioningCLIError("INVALID_CONFIGURATION")
	url = make_url(raw_url)
	if (
		url.drivername != "postgresql+pg8000"
		or url.host not in ("127.0.0.1", "localhost")
		or url.port != 5434
		or not url.password
	):
		raise ProvisioningCLIError("INVALID_CONFIGURATION")
	if (
		url.username == "calmops_key_provisioner"
		and url.database == "calmops"
	):
		return url

	match = re.fullmatch(
		r"calmops_key_provisioner_run_([0-9a-f]{12})",
		url.username or "",
		re.ASCII,
	)
	test_mode = os.environ.get(
		"CALMOPS_KEY_PROVISIONER_TEST_MODE"
	) == "1"
	if (
		not test_mode
		or match is None
		or _RUN_ID.fullmatch(match.group(1)) is None
		or url.database != f"calmops_test_run_{match.group(1)}"
	):
		raise ProvisioningCLIError("INVALID_CONFIGURATION")
	return url


def _assert_connection_identity(engine: Engine, url: URL) -> None:
	with engine.connect() as connection:
		identity = connection.execute(
			text("SELECT current_database(), current_user")
		).one()
	if identity != (url.database, url.username):
		raise ProvisioningCLIError("INVALID_CONFIGURATION")


def _assert_protected_directory(directory: Path) -> None:
	if os.name == "nt":
		command = (
			"$ErrorActionPreference='Stop'; "
			"$path=$env:CALMOPS_TOKEN_DIRECTORY_TO_CHECK; "
			"$acl=Get-Acl -LiteralPath $path; "
			"$userSid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
			"$rules=@($acl.Access | ForEach-Object { "
			"$sid=$_.IdentityReference.Translate("
			"[Security.Principal.SecurityIdentifier]).Value; "
			"[PSCustomObject]@{Sid=$sid;Type=$_.AccessControlType.ToString()} "
			"}); "
			"@{UserSid=$userSid;Rules=$rules} | ConvertTo-Json -Compress"
		)
		child_env = os.environ.copy()
		child_env["CALMOPS_TOKEN_DIRECTORY_TO_CHECK"] = str(directory)
		try:
			result = subprocess.run(
				[
					"powershell.exe",
					"-NoLogo",
					"-NoProfile",
					"-NonInteractive",
					"-Command",
					command,
				],
				check=True,
				capture_output=True,
				text=True,
				env=child_env,
			)
			acl = json.loads(result.stdout)
			user_sid = acl["UserSid"]
			rules = acl["Rules"]
			if isinstance(rules, dict):
				rules = [rules]
			elif rules is None:
				rules = []
		except subprocess.CalledProcessError as error:
			error_output = (error.stderr or "").casefold()
			category = (
				"ACL_ACCESS_DENIED"
				if "access is denied" in error_output
				or "unauthorizedaccess" in error_output
				else "ACL_VERIFICATION_FAILED"
			)
			raise ProvisioningCLIError(category) from None
		except PermissionError:
			raise ProvisioningCLIError("ACL_ACCESS_DENIED") from None
		except (
			OSError,
			json.JSONDecodeError,
			KeyError,
			TypeError,
		):
			raise ProvisioningCLIError("ACL_VERIFICATION_FAILED") from None

		allowed_sids = {user_sid, "S-1-5-18", "S-1-5-32-544"}
		if any(
			rule.get("Type") == "Allow"
			and rule.get("Sid") not in allowed_sids
			for rule in rules
		):
			raise ProvisioningCLIError("ACL_UNSAFE")
		return

	mode = stat.S_IMODE(directory.stat().st_mode)
	if mode & 0o077:
		raise ProvisioningCLIError("ACL_UNSAFE")


def _write_token_file(path: Path, token: str) -> None:
	parent = path.parent.resolve(strict=True)
	if not parent.is_dir():
		raise ProvisioningCLIError("TOKEN_FILE_CREATION_FAILED")
	_assert_protected_directory(parent)
	target = parent / path.name
	if target.exists():
		raise ProvisioningCLIError("TOKEN_FILE_CREATION_FAILED")
	fd: int | None = None
	created = False
	try:
		fd = os.open(
			target,
			os.O_WRONLY | os.O_CREAT | os.O_EXCL,
			0o600,
		)
		created = True
		with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as token_file:
			fd = None
			token_file.write(token)
			token_file.write("\n")
			token_file.flush()
			os.fsync(token_file.fileno())
	except OSError:
		if fd is not None:
			os.close(fd)
		if created:
			target.unlink(missing_ok=True)
		raise


def _build_parser() -> argparse.ArgumentParser:
	parser = argparse.ArgumentParser(description=__doc__)
	subparsers = parser.add_subparsers(dest="action", required=True)

	create = subparsers.add_parser("create", help="create a service API key")
	create.add_argument("--service-id", required=True, type=UUID)
	create.add_argument("--token-file", required=True, type=Path)
	create.add_argument("--expires-in-days", type=int)

	revoke = subparsers.add_parser("revoke", help="revoke a service API key")
	revoke.add_argument("--service-id", required=True, type=UUID)
	revoke.add_argument("--public-id", required=True)
	return parser


def run(argv: list[str] | None = None) -> int:
	args = _build_parser().parse_args(argv)
	try:
		url = _database_url()
		if args.action == "create":
			now = datetime.now(timezone.utc)
			if args.expires_in_days is not None and args.expires_in_days < 1:
				raise ProvisioningCLIError("INVALID_CONFIGURATION")
			expires_at = (
				now + timedelta(days=args.expires_in_days)
				if args.expires_in_days is not None
				else None
			)
			target = args.token_file
			if not target.parent.is_dir():
				raise ProvisioningCLIError("TOKEN_FILE_CREATION_FAILED")
			_assert_protected_directory(target.parent.resolve(strict=True))
			if target.exists():
				raise ProvisioningCLIError("TOKEN_FILE_CREATION_FAILED")

			engine = create_engine(url, pool_pre_ping=True)
			try:
				_assert_connection_identity(engine, url)
				with Session(engine) as db:
					with db.begin():
						try:
							credential = provision_service_key(
								db,
								args.service_id,
								now=now,
								expires_at=expires_at,
							)
						except CredentialProvisioningError:
							raise ProvisioningCLIError("INVALID_SERVICE") from None
				try:
					_write_token_file(target, credential.bearer_token)
				except (OSError, ProvisioningCLIError) as error:
					try:
						with Session(engine) as db:
							with db.begin():
								revoked = revoke_service_key(
									db,
									args.service_id,
									credential.public_id,
								)
					except SQLAlchemyError as revoke_error:
						raise ProvisioningCLIError(
							_database_failure_category(revoke_error)
						) from None
					if not revoked:
						raise ProvisioningCLIError("INVALID_CREDENTIAL") from None
					category = (
						error.category
						if isinstance(error, ProvisioningCLIError)
						else "TOKEN_FILE_CREATION_FAILED"
					)
					raise ProvisioningCLIError(category) from None
			finally:
				engine.dispose()
			print(
				f"Credential {credential.public_id} created; the one-time "
				f"token was saved to {target}."
			)
			return 0

		engine = create_engine(url, pool_pre_ping=True)
		try:
			_assert_connection_identity(engine, url)
			with Session(engine) as db:
				with db.begin():
					try:
						revoked = revoke_service_key(
							db,
							args.service_id,
							args.public_id,
						)
					except CredentialProvisioningError:
						raise ProvisioningCLIError("INVALID_CREDENTIAL") from None
		finally:
			engine.dispose()
		if not revoked:
			raise ProvisioningCLIError("INVALID_CREDENTIAL")
		print(f"Credential {args.public_id} revoked.")
		return 0
	except (
		ProvisioningCLIError,
		SQLAlchemyError,
		ValueError,
		OSError,
	) as error:
		category = (
			error.category
			if isinstance(error, ProvisioningCLIError)
			else _database_failure_category(error)
			if isinstance(error, SQLAlchemyError)
			else "INVALID_CONFIGURATION"
		)
		print(f"{category}: Credential operation failed.", file=sys.stderr)
		return 1


if __name__ == "__main__":
	try:
		exit_code = run()
	except Exception:
		print("UNEXPECTED_ERROR: Credential operation failed.", file=sys.stderr)
		exit_code = 1
	raise SystemExit(exit_code)
