import json
import subprocess

import pytest
from sqlalchemy.exc import OperationalError

from scripts import provision_service_key
from scripts import run_migration_tests


def test_acl_check_passes_directory_through_child_environment(
	monkeypatch,
	tmp_path,
) -> None:
	user_sid = "S-1-5-21-1000"
	rules = [{"Sid": user_sid, "Type": "Allow"}]
	captured: dict[str, object] = {}

	def run(command, **kwargs):
		captured["command"] = command
		captured["env"] = kwargs["env"]
		return subprocess.CompletedProcess(
			command,
			0,
			json.dumps({"UserSid": user_sid, "Rules": rules}),
			"",
		)

	monkeypatch.setattr(provision_service_key.subprocess, "run", run)

	provision_service_key._assert_protected_directory(tmp_path)

	command = captured["command"]
	assert command[-2] == "-Command"
	assert len(command) == 6
	assert "$path=$env:CALMOPS_TOKEN_DIRECTORY_TO_CHECK" in command[-1]
	assert "$args[0]" not in command[-1]
	assert captured["env"]["CALMOPS_TOKEN_DIRECTORY_TO_CHECK"] == str(tmp_path)


def test_acl_access_denial_has_sanitized_category(
	monkeypatch,
	tmp_path,
) -> None:
	def run(command, **kwargs):
		assert kwargs["check"] is True
		raise subprocess.CalledProcessError(
			1,
			command,
			stderr="Get-Acl: Access is denied.",
		)

	monkeypatch.setattr(provision_service_key.subprocess, "run", run)

	with pytest.raises(provision_service_key.ProvisioningCLIError) as error:
		provision_service_key._assert_protected_directory(tmp_path)

	assert error.value.category == "ACL_ACCESS_DENIED"


def test_runner_distinguishes_cli_exit_from_token_exposure() -> None:
	failure = subprocess.CompletedProcess(
		["provision_service_key.py"],
		1,
		"",
		"INVALID_SERVICE: Credential operation failed.",
	)
	with pytest.raises(RuntimeError, match="exit code 1.*INVALID_SERVICE"):
		run_migration_tests._assert_provisioner_cli_result(
			failure,
			"creation",
		)

	exposed = subprocess.CompletedProcess(
		["provision_service_key.py"],
		1,
		"",
		"co1." + "a" * 32 + "." + "b" * 64,
	)
	with pytest.raises(RuntimeError, match="exposed a bearer token") as error:
		run_migration_tests._assert_provisioner_cli_result(
			exposed,
			"creation",
		)
	assert "co1." not in str(error.value)


def test_runner_parses_only_allowlisted_cli_failure_categories() -> None:
	assert (
		run_migration_tests._provisioner_cli_failure_category(
			"INVALID_SERVICE: Credential operation failed."
		)
		== "INVALID_SERVICE"
	)
	assert (
		run_migration_tests._provisioner_cli_failure_category(
			"Traceback: secret details"
		)
		== "UNEXPECTED_ERROR"
	)


def test_runner_invokes_cli_as_a_backend_module() -> None:
	command = run_migration_tests._provisioner_cli_command(
		"revoke",
		"--public-id",
		"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
	)

	assert command[1:3] == ["-m", "scripts.provision_service_key"]
	assert command[-3:] == [
		"revoke",
		"--public-id",
		"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
	]


def test_cli_sanitizes_database_connectivity_and_permission_categories() -> None:
	permission_error = OperationalError(
		"SELECT 1",
		{},
		Exception({"C": "42501"}),
	)
	connection_error = OperationalError("SELECT 1", {}, OSError("offline"))

	assert (
		provision_service_key._database_failure_category(permission_error)
		== "DATABASE_PERMISSION_DENIED"
	)
	assert (
		provision_service_key._database_failure_category(connection_error)
		== "DATABASE_CONNECTION_FAILED"
	)
