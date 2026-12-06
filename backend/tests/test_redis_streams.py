import asyncio
import json
import math
import os
import re
import subprocess
import time
from collections.abc import Coroutine, Generator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import (
	ResponseError,
	TimeoutError as RedisTimeoutError,
)
from sqlalchemy import delete, select, text

from app.core.config import Settings
from app.core.database import SessionLocal
from app.core.redis import (
	RedisAuthenticationError,
	RedisConnectionManager,
	RedisConfigurationError,
	RedisIntegrationError,
	RedisConnectionConfig,
	RedisUnavailableError,
)
from app.integrations.redis_streams import (
	RedisCapacityError,
	RedisEvent,
	RedisPublicationOutcomeUnknown,
	RedisStreamError,
	RedisStreams,
)
from app.models.service import Service
from app.models.service_api_key import ServiceAPIKey
from app.models.telemetry import (
	OutboxAttempt,
	OutboxEvent,
	ProcessingReceipt,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
)
from app.schemas.telemetry import TelemetryBatch
from app.services.outbox_publisher import publish_claimed_batch
from app.services.telemetry import ingest
from app.services.telemetry_auth import verifier
from app.services.telemetry_processing import consume_batch
from app.testing import load_test_database_url

T = TypeVar("T")
TEST_URL = os.environ.get(
	"CALMOPS_REDIS_TEST_URL",
	"redis://127.0.0.1:6380/0",
)
_TEST_STREAMS: list[tuple[str, str | None]] = []


def _secret_file(name: str, default_name: str) -> Path:
	override = os.environ.get(name)
	if override:
		return Path(override)
	local_app_data = os.environ.get(
		"LOCALAPPDATA",
		str(Path.home() / "AppData" / "Local"),
	)
	return Path(local_app_data) / "CalmOps" / "redis" / "test" / default_name


def _password(path: Path) -> str:
	if not path.is_file():
		raise RuntimeError(
			"Isolated Redis credentials are missing; run the protected "
			"credential provisioner for the Test environment."
		)
	return path.read_text(encoding="utf-8").strip()


def _acl_file() -> Path:
	override = os.environ.get("CALMOPS_REDIS_TEST_ACL_FILE")
	if not override:
		override = os.environ.get("CALMOPS_REDIS_ACL_FILE")
	if override:
		return Path(override)
	local_app_data = os.environ.get(
		"LOCALAPPDATA",
		str(Path.home() / "AppData" / "Local"),
	)
	return Path(local_app_data) / "CalmOps" / "redis" / "test" / "users.acl"


def _assert_isolated_endpoint() -> None:
	endpoint = urlsplit(TEST_URL)
	if endpoint.hostname != "127.0.0.1" or endpoint.port != 6380:
		raise RuntimeError(
			"Redis integration tests require the isolated loopback endpoint "
			"127.0.0.1:6380."
		)
	container = _inspect_test_container()
	if container.get("State", {}).get("Health", {}).get("Status") != "healthy":
		raise RuntimeError(
			"Refusing Redis test operations: test container is not healthy."
		)
	_verify_test_credentials()


def _wait_for_isolated_endpoint(timeout_seconds: float = 15) -> None:
	deadline = time.monotonic() + timeout_seconds
	while True:
		container = _inspect_test_container()
		if container.get("State", {}).get("Health", {}).get("Status") == "healthy":
			_assert_isolated_endpoint()
			return
		if time.monotonic() >= deadline:
			raise RuntimeError(
				"Isolated Redis test container did not become healthy after restart."
			)
		time.sleep(0.1)


def _settings(
	*,
	url: str = TEST_URL,
	password: str | None = None,
	socket_timeout: float = 7.0,
) -> Settings:
	return Settings(
		_env_file=None,
		REDIS_ENABLED=True,
		REDIS_URL=url,
		REDIS_USERNAME="calmops_app",
		REDIS_PASSWORD=SecretStr(
			password
			if password is not None
			else _password(_secret_file(
				"CALMOPS_REDIS_TEST_PASSWORD_FILE",
				"app-password.txt",
			))
		),
		REDIS_CONNECT_TIMEOUT_SECONDS=0.5,
		REDIS_SOCKET_TIMEOUT_SECONDS=socket_timeout,
		REDIS_HEALTH_CHECK_INTERVAL_SECONDS=0,
		REDIS_MAX_CONNECTIONS=10,
	)


def _streams(manager: RedisConnectionManager) -> RedisStreams:
	return RedisStreams(
		manager.client,
		socket_timeout_seconds=(
			manager.configuration.socket_timeout_seconds
		),
	)


def _admin_client() -> Redis:
	admin_password = _password(_secret_file(
		"CALMOPS_REDIS_TEST_ADMIN_PASSWORD_FILE",
		"admin-password.txt",
	))
	return Redis.from_url(
		TEST_URL,
		username="calmops_admin",
		password=admin_password,
		decode_responses=True,
		socket_connect_timeout=1,
		socket_timeout=2,
	)


def _verify_test_credentials() -> None:
	async def verify() -> None:
		manager = RedisConnectionManager(_settings())
		admin = _admin_client()
		try:
			await manager.connect()
			assert await manager.client.ping() is True
			assert await admin.ping() is True
		finally:
			await manager.close()
			await admin.aclose()

	_run(verify())


def _run(coroutine: Coroutine[Any, Any, T]) -> T:
	return asyncio.run(coroutine)


def _new_stream(group: str | None) -> str:
	stream = f"calmops:test:{uuid4().hex}"
	_TEST_STREAMS.append((stream, group))
	return stream


@pytest.fixture(autouse=True)
def cleanup_test_streams() -> Generator[None, None, None]:
	_TEST_STREAMS.clear()
	yield
	if not _TEST_STREAMS:
		return
	_assert_isolated_endpoint()

	async def cleanup() -> None:
		admin = _admin_client()
		try:
			for stream, group in _TEST_STREAMS:
				if group is not None:
					pending = await admin.xpending(stream, group)
					if pending["pending"]:
						raise RuntimeError(
							"Refusing to delete a Redis test stream with pending messages."
						)
					await admin.xgroup_destroy(stream, group)
				await admin.delete(stream)
		finally:
			await admin.aclose()

	_run(cleanup())


def _inspect_test_container() -> dict[str, Any]:
	result = subprocess.run(
		["docker", "inspect", "calmops-redis-test"],
		check=True,
		capture_output=True,
		text=True,
		timeout=15,
	)
	containers = json.loads(result.stdout)
	if len(containers) != 1:
		raise RuntimeError("The isolated Redis test container was not found.")
	container = containers[0]
	if (
		container.get("Name") != "/calmops-redis-test"
		or container.get("Image")
		!= "sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
		or container.get("State", {}).get("Status") != "running"
		or container.get("State", {}).get("Health", {}).get("Status")
		not in {"healthy", "starting"}
	):
		raise RuntimeError(
			"Refusing Redis test operations: container name, image or health differs."
		)
	volume_names = {
		mount.get("Name")
		for mount in container.get("Mounts", [])
		if mount.get("Type") == "volume"
	}
	networks = container.get("NetworkSettings", {}).get("Networks", {})
	mount_targets = {
		mount.get("Destination"): mount
		for mount in container.get("Mounts", [])
	}
	bindings = container.get("NetworkSettings", {}).get("Ports", {}).get(
		"6379/tcp",
	)
	expected_secret_targets = {
		"/run/secrets/redis-users.acl",
		"/run/secrets/redis_test_app_password",
	}
	credential_paths = (
		_secret_file("CALMOPS_REDIS_TEST_PASSWORD_FILE", "app-password.txt"),
		_secret_file(
			"CALMOPS_REDIS_TEST_ADMIN_PASSWORD_FILE",
			"admin-password.txt",
		),
		_acl_file(),
	)
	if (
		"calmops-redis-test-data" not in volume_names
		or mount_targets.get("/data", {}).get("Name")
		!= "calmops-redis-test-data"
		or mount_targets.get("/data", {}).get("Type") != "volume"
		or set(networks) != {"calmops-redis-test-net"}
		or not bindings
		or len(bindings) != 1
		or bindings[0].get("HostIp") != "127.0.0.1"
		or bindings[0].get("HostPort") != "6380"
		or not expected_secret_targets.issubset(mount_targets)
		or any(
			mount_targets[target].get("RW") is not False
			for target in expected_secret_targets
		)
		or any(not path.is_file() or path.stat().st_size == 0 for path in credential_paths)
	):
		raise RuntimeError(
			"Refusing Redis test operations: volume, network, port or credentials differ."
		)
	return container


def test_authenticated_connection_and_clean_shutdown() -> None:
	_assert_isolated_endpoint()

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		assert await manager.client.ping() is True
		await manager.close()

	_run(exercise())


def test_invalid_credentials_are_rejected() -> None:
	_assert_isolated_endpoint()

	async def exercise() -> None:
		manager = RedisConnectionManager(
			_settings(password="invalid-test-credential")
		)
		with pytest.raises(RedisAuthenticationError):
			await manager.connect()
		await manager.close()

	_run(exercise())


def test_stream_publication_retrieval_and_idempotent_group_creation() -> None:
	_assert_isolated_endpoint()
	group = "integration-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			assert await streams.create_consumer_group(stream, group) is True
			assert await streams.create_consumer_group(stream, group) is False
			event = RedisEvent(
				event_id=f"event-{uuid4().hex}",
				payload={"kind": "test", "value": 7},
			)
			published = await streams.publish(stream, event)
			entries = await manager.client.xrange(stream)
			assert len(entries) == 1
			assert entries[0][0] == published.entry_id
			assert entries[0][1]["event_id"] == event.event_id
			assert json.loads(entries[0][1]["payload"]) == event.payload
		finally:
			await manager.close()

	_run(exercise())


def test_delivery_is_pending_until_successful_processing_is_acknowledged() -> None:
	_assert_isolated_endpoint()
	group = "delivery-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			event = RedisEvent(f"event-{uuid4().hex}", {"ok": True})
			published = await streams.publish(stream, event)
			delivery = await streams.read_group(
				stream,
				group,
				"consumer-a",
				count=1,
				block_ms=100,
			)
			assert len(delivery) == 1
			assert delivery[0].entry_id == published.entry_id
			assert delivery[0].event_id == event.event_id
			assert (await streams.pending(stream, group)).count == 1

			processed_successfully = True
			if processed_successfully:
				assert await streams.acknowledge(
					stream,
					group,
					delivery[0].entry_id,
				) == 1
			assert (await streams.pending(stream, group)).count == 0
		finally:
			await manager.close()

	_run(exercise())


def test_unacknowledged_delivery_remains_pending() -> None:
	_assert_isolated_endpoint()
	group = "pending-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			await streams.publish(
				stream,
				RedisEvent(f"event-{uuid4().hex}", {"status": "unprocessed"}),
			)
			delivery = await streams.read_group(
				stream,
				group,
				"consumer-a",
				count=1,
				block_ms=100,
			)
			pending = await streams.pending(stream, group)
			assert len(delivery) == 1
			assert pending.count == 1
			assert pending.minimum_entry_id == delivery[0].entry_id
			assert pending.maximum_entry_id == delivery[0].entry_id
			recovered = await streams.recover_abandoned(
				stream,
				group,
				"consumer-b",
				min_idle_ms=0,
				count=1,
			)
			assert recovered.entries[0].entry_id == delivery[0].entry_id
			assert await streams.acknowledge(
				stream,
				group,
				delivery[0].entry_id,
			) == 1
		finally:
			await manager.close()

	_run(exercise())


def test_abandoned_message_is_reclaimed_with_xautoclaim() -> None:
	_assert_isolated_endpoint()
	group = "abandoned-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			event = RedisEvent(f"event-{uuid4().hex}", {"recover": True})
			await streams.publish(stream, event)
			first_delivery = await streams.read_group(
				stream,
				group,
				"abandoned-consumer",
				count=1,
				block_ms=100,
			)
			await asyncio.sleep(0.03)
			claimed = await streams.recover_abandoned(
				stream,
				group,
				"recovery-consumer",
				min_idle_ms=10,
				count=1,
			)
			assert len(claimed.entries) == 1
			assert claimed.entries[0].event_id == event.event_id
			assert claimed.entries[0].entry_id == first_delivery[0].entry_id
			assert await streams.acknowledge(
				stream,
				group,
				claimed.entries[0].entry_id,
			) == 1
		finally:
			await manager.close()

	_run(exercise())


def test_new_consumer_recovers_messages_from_stopped_consumer() -> None:
	_assert_isolated_endpoint()
	group = "consumer-restart-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		first_manager = RedisConnectionManager(_settings())
		await first_manager.connect()
		streams = _streams(first_manager)
		await streams.create_consumer_group(stream, group)
		published = await streams.publish(
			stream,
			RedisEvent(f"event-{uuid4().hex}", {"restart": True}),
		)
		first_delivery = await streams.read_group(
			stream,
			group,
			"before-restart",
			count=1,
			block_ms=100,
		)
		await first_manager.close()

		restarted_manager = RedisConnectionManager(_settings())
		await restarted_manager.connect()
		try:
			restarted_streams = _streams(restarted_manager)
			claimed = await restarted_streams.recover_abandoned(
				stream,
				group,
				"after-restart",
				min_idle_ms=0,
				count=1,
			)
			assert first_delivery[0].entry_id == published.entry_id
			assert len(claimed.entries) == 1
			assert claimed.entries[0].entry_id == published.entry_id
			assert await restarted_streams.acknowledge(
				stream,
				group,
				published.entry_id,
			) == 1
		finally:
			await restarted_manager.close()

	_run(exercise())


def test_graceful_container_restart_preserves_stream_and_pending_state() -> None:
	_assert_isolated_endpoint()
	group = "graceful-restart-group"
	stream = _new_stream(group)

	async def prepare() -> str:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		admin = _admin_client()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			published = await streams.publish(
				stream,
				RedisEvent(f"event-{uuid4().hex}", {"persist": True}),
			)
			await streams.read_group(
				stream,
				group,
				"before-graceful-restart",
				count=1,
				block_ms=100,
			)
			assert (await streams.pending(stream, group)).count == 1
			await admin.bgrewriteaof()
			deadline = time.monotonic() + 15
			while True:
				persistence = await admin.info("persistence")
				if persistence["aof_rewrite_in_progress"] == 0:
					if persistence["aof_last_bgrewrite_status"] != "ok":
						raise AssertionError("Redis test AOF rewrite did not complete.")
					break
				if time.monotonic() >= deadline:
					raise AssertionError("Redis test AOF rewrite timed out.")
				await asyncio.sleep(0.1)
			return published.entry_id
		finally:
			await manager.close()
			await admin.aclose()

	entry_id = _run(prepare())
	_assert_isolated_endpoint()
	subprocess.run(
		["docker", "restart", "--time", "10", "calmops-redis-test"],
		check=True,
		capture_output=True,
		text=True,
		timeout=25,
	)
	_wait_for_isolated_endpoint()

	async def verify() -> None:
		manager = RedisConnectionManager(_settings())
		deadline = time.monotonic() + 15
		while True:
			try:
				await manager.connect()
				break
			except RedisUnavailableError:
				if time.monotonic() >= deadline:
					raise
				await asyncio.sleep(0.2)
				manager = RedisConnectionManager(_settings())
		try:
			streams = _streams(manager)
			entries = await manager.client.xrange(stream)
			assert any(item[0] == entry_id for item in entries)
			assert (await streams.pending(stream, group)).count == 1
			recovered = await streams.recover_abandoned(
				stream,
				group,
				"after-graceful-restart",
				min_idle_ms=0,
				count=1,
			)
			assert recovered.entries[0].entry_id == entry_id
			assert await streams.acknowledge(stream, group, entry_id) == 1
		finally:
			await manager.close()

	_run(verify())


def test_duplicate_delivery_uses_stable_event_id_for_idempotency() -> None:
	_assert_isolated_endpoint()
	group = "idempotency-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			event = RedisEvent(f"stable-{uuid4().hex}", {"effect": "once"})
			published = await streams.publish(stream, event)
			first = await streams.read_group(
				stream,
				group,
				"consumer-a",
				count=1,
				block_ms=100,
			)
			duplicate = await streams.recover_abandoned(
				stream,
				group,
				"consumer-b",
				min_idle_ms=0,
				count=1,
			)
			processed: set[str] = set()
			side_effects = 0
			for delivery in (first[0], duplicate.entries[0]):
				if delivery.event_id not in processed:
					processed.add(delivery.event_id)
					side_effects += 1
			assert first[0].entry_id == published.entry_id
			assert duplicate.entries[0].event_id == event.event_id
			assert side_effects == 1
			assert await streams.acknowledge(
				stream,
				group,
				published.entry_id,
			) == 1
		finally:
			await manager.close()

	_run(exercise())


def test_connection_and_socket_timeouts_are_reported_safely() -> None:
	_assert_isolated_endpoint()
	unavailable = RedisConnectionManager(
		_settings(url="redis://127.0.0.1:6399/0")
	)
	with pytest.raises(RedisUnavailableError):
		_run(unavailable.connect())

	async def exercise_socket_timeout() -> None:
		manager = RedisConnectionManager(_settings(socket_timeout=0.05))
		admin = _admin_client()
		await manager.connect()
		try:
			await admin.execute_command("CLIENT", "PAUSE", 400, "ALL")
			with pytest.raises(RedisUnavailableError):
				await manager.connect()
		finally:
			await manager.close()
			await admin.aclose()
			await asyncio.sleep(0.45)

	_run(exercise_socket_timeout())


def test_publish_timeout_is_reported_as_ambiguous() -> None:
	class TimedOutClient:
		def __init__(self) -> None:
			self.calls = 0

		async def xadd(self, *_args: Any, **_kwargs: Any) -> str:
			self.calls += 1
			raise RedisTimeoutError()

	client = TimedOutClient()
	streams = RedisStreams(
		client,  # type: ignore[arg-type]
		socket_timeout_seconds=7.0,
	)
	with pytest.raises(RedisPublicationOutcomeUnknown):
		_run(streams.publish(
			"calmops:test:ambiguous",
			RedisEvent(f"event-{uuid4().hex}", {"result": "unknown"}),
		))
	assert client.calls == 1


def test_stream_diagnostics_include_group_and_consumer_state() -> None:
	_assert_isolated_endpoint()
	group = "diagnostic-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			await streams.publish(
				stream,
				RedisEvent(f"event-{uuid4().hex}", {"diagnostic": True}),
			)
			delivery = await streams.read_group(
				stream,
				group,
				"diagnostic-consumer",
				count=1,
				block_ms=100,
			)
			report = await streams.diagnostics(stream)
			assert report.stream["length"] == 1
			assert report.groups[0]["name"] == group
			assert report.consumers[group][0]["name"] == "diagnostic-consumer"
			await streams.acknowledge(stream, group, delivery[0].entry_id)
		finally:
			await manager.close()

	_run(exercise())


def test_memory_exhaustion_is_controlled_without_event_eviction() -> None:
	_assert_isolated_endpoint()
	stream = f"calmops:test:capacity:{uuid4().hex}"
	_TEST_STREAMS.append((stream, None))

	async def exercise() -> bool:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		admin = _admin_client()
		try:
			policy = await admin.config_get("maxmemory-policy")
			assert policy["maxmemory-policy"] == "noeviction"
			streams = _streams(manager)
			sentinel = await streams.publish(
				stream,
				RedisEvent(
					f"capacity-sentinel-{uuid4().hex}",
					{"preserved": True},
				),
			)
			payload = {"blob": "x" * 800_000}
			for index in range(64):
				try:
					await streams.publish(
						stream,
						RedisEvent(f"capacity-{index}-{uuid4().hex}", payload),
					)
				except RedisCapacityError:
					entries = await manager.client.xrange(stream)
					return any(entry_id == sentinel.entry_id for entry_id, _ in entries)
			return False
		finally:
			await manager.close()
			await admin.aclose()

	assert _run(exercise())


@pytest.mark.parametrize(
	"url",
	[
		"redis://user:password@127.0.0.1:6380/0",
		"redis://127.0.0.1:6380/0?db=1",
		"redis://127.0.0.1:0/0",
		"redis://127.0.0.1:65536/0",
		"redis://127.0.0.1:invalid/0",
		"redis://127.0.0.1:/0",
		"redis://:6380/0",
		"redis://127.0.0.1:6380/1",
		"redis://127.0.0.1:6380/0#fragment",
	],
)
def test_redis_connection_config_rejects_unsafe_urls(url: str) -> None:
	_assert_isolated_endpoint()
	with pytest.raises(RedisConfigurationError):
		RedisConnectionConfig.from_settings(_settings(url=url))


def test_blocking_read_must_be_shorter_than_socket_timeout() -> None:
	_assert_isolated_endpoint()
	manager = RedisConnectionManager(_settings(socket_timeout=1.0))
	streams = _streams(manager)
	with pytest.raises(ValueError, match="shorter than"):
		_run(
			streams.read_group(
				"calmops:test:timeout-validation",
				"group",
				"consumer",
				block_ms=1_000,
			)
		)
	_run(manager.close())


def test_xautoclaim_returns_deleted_pending_entry_ids() -> None:
	_assert_isolated_endpoint()
	group = "deleted-entry-group"
	stream = _new_stream(group)

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		admin = _admin_client()
		await manager.connect()
		try:
			streams = _streams(manager)
			await streams.create_consumer_group(stream, group)
			published = await streams.publish(
				stream,
				RedisEvent(f"event-{uuid4().hex}", {"deleted": True}),
			)
			delivery = await streams.read_group(
				stream,
				group,
				"before-delete",
				count=1,
				block_ms=100,
			)
			assert delivery[0].entry_id == published.entry_id
			assert await admin.xdel(stream, published.entry_id) == 1

			claimed = await streams.recover_abandoned(
				stream,
				group,
				"after-delete",
				min_idle_ms=0,
				count=1,
			)
			assert claimed.entries == ()
			assert claimed.deleted_entry_ids == (published.entry_id,)
			assert (await streams.pending(stream, group)).count == 0
		finally:
			await manager.close()
			await admin.aclose()

	_run(exercise())


def test_non_finite_json_values_are_rejected_before_publication() -> None:
	class UnusedClient:
		async def xadd(self, *_args: Any, **_kwargs: Any) -> str:
			raise AssertionError("XADD must not run for invalid JSON.")

	streams = RedisStreams(
		UnusedClient(),  # type: ignore[arg-type]
		socket_timeout_seconds=7.0,
	)
	for value in (math.nan, math.inf, -math.inf):
		with pytest.raises(ValueError):
			_run(
				streams.publish(
					"calmops:test:non-finite",
					RedisEvent(f"event-{uuid4().hex}", {"value": value}),
				)
			)


def test_connection_pool_retry_policy_is_zero_and_runs_once() -> None:
	_assert_isolated_endpoint()
	manager = RedisConnectionManager(_settings())
	retry = manager.pool.connection_kwargs["retry"]
	assert isinstance(retry, Retry)
	assert isinstance(retry._backoff, NoBackoff)
	assert retry._retries == 0
	attempts = 0

	async def fail() -> None:
		nonlocal attempts
		attempts += 1
		raise RedisTimeoutError()

	async def handle_failure(_error: RedisTimeoutError) -> None:
		return None

	with pytest.raises(RedisTimeoutError):
		_run(retry.call_with_retry(fail, handle_failure))
	assert attempts == 1
	_run(manager.close())


def test_app_acl_denies_unauthorized_commands_and_keys() -> None:
	_assert_isolated_endpoint()

	async def exercise() -> None:
		manager = RedisConnectionManager(_settings())
		await manager.connect()
		try:
			with pytest.raises(ResponseError):
				await manager.client.set("calmops:test:acl-command", "denied")
			with pytest.raises(ResponseError):
				await manager.client.xadd(
					"unauthorized:key",
					{"event_id": "denied", "payload": "{}"},
				)
		finally:
			await manager.close()

	_run(exercise())


def test_redis_stream_error_hierarchy_is_consistent() -> None:
	assert issubclass(RedisStreamError, RedisIntegrationError)
	assert issubclass(RedisCapacityError, RedisStreamError)
	assert issubclass(RedisPublicationOutcomeUnknown, RedisStreamError)


def test_authenticated_telemetry_publishes_and_receives_durable_receipt() -> None:
	_, database_name = load_test_database_url()
	if re.fullmatch(r"calmops_test_run_[0-9a-f]{12}", database_name) is None:
		pytest.skip("end-to-end pipeline test requires a run-unique disposable database")
	_assert_isolated_endpoint()

	stream_group = f"e2e-{uuid4().hex}"
	stream = _new_stream(stream_group)
	manager = RedisConnectionManager(_settings())
	db = SessionLocal()
	service_id = None
	event_id = None
	now = datetime.now(timezone.utc)

	async def exercise() -> None:
		nonlocal service_id, event_id
		try:
			identity = db.execute(
				text("SELECT current_database(), current_user")
			).one()
			assert identity == (database_name, "calmops_test_rw")
			await manager.connect()

			service = Service(
				name=f"e2e-{uuid4()}",
				environment="test",
				is_active=True,
			)
			db.add(service)
			db.flush()
			service_id = service.id
			secret = uuid4().hex + uuid4().hex
			public_id = uuid4().hex
			db.add(
				ServiceAPIKey(
					public_key_id=public_id,
					service_id=service.id,
					tenant_id=service.tenant_id,
					verifier_hash=verifier(secret),
				)
			)
			db.commit()

			batch = TelemetryBatch.model_validate(
				{
					"contract_version": "1.0",
					"events": [
						{
							"kind": "log",
							"idempotency_key": f"e2e-{uuid4().hex}",
							"event_time": now.isoformat(),
							"body": "pipeline acceptance",
						}
					],
				}
			)
			response = ingest(
				db,
				f"Bearer co1.{public_id}.{secret}",
				batch,
			)
			assert response.accepted_count == 1
			event_id = response.results[0].event_id
			outbox = db.scalar(
				select(OutboxEvent).where(OutboxEvent.event_id == event_id)
			)
			assert outbox is not None
			outbox.destination = stream
			db.commit()

			streams = _streams(manager)
			await streams.create_consumer_group(
				stream,
				stream_group,
				start_id="$",
			)
			claimed = await publish_claimed_batch(
				db,
				streams,
				uuid4(),
				datetime.now(timezone.utc),
				batch_size=1,
				destination=stream,
			)
			assert len(claimed) == 1
			assert claimed[0].event_id == event_id

			processed, quarantined = await consume_batch(
				db,
				streams,
				stream,
				stream_group,
				"e2e-worker",
				count=1,
				block_ms=1,
			)
			assert (processed, quarantined) == (1, 0)
			db.refresh(outbox)
			assert outbox.state == "processed"
			assert db.scalar(
				select(ProcessingReceipt.id).where(
					ProcessingReceipt.event_id == event_id
				)
			) is not None
			assert (await streams.pending(stream, stream_group)).count == 0
		finally:
			db.rollback()
			if service_id is not None:
				if event_id is not None:
					outbox_ids = select(OutboxEvent.id).where(
						OutboxEvent.event_id == event_id
					)
					db.execute(
						delete(OutboxAttempt).where(
							OutboxAttempt.outbox_event_id.in_(outbox_ids)
						)
					)
					db.execute(
						delete(ProcessingReceipt).where(
							ProcessingReceipt.event_id == event_id
						)
					)
					db.execute(
						delete(StreamQuarantine).where(
							StreamQuarantine.event_id == event_id
						)
					)
					db.execute(
						delete(OutboxEvent).where(
							OutboxEvent.event_id == event_id
						)
					)
					db.execute(
						delete(TelemetryEvent).where(
							TelemetryEvent.event_id == event_id
						)
					)
					db.execute(
						delete(TelemetryEventKey).where(
							TelemetryEventKey.event_id == event_id
						)
					)
				db.execute(
					delete(ServiceAPIKey).where(
						ServiceAPIKey.service_id == service_id
					)
				)
				db.execute(
					delete(Service).where(Service.id == service_id)
				)
				db.commit()
			db.close()
			await manager.close()

	_run(exercise())


def test_invalid_stream_envelope_is_returned_for_database_quarantine() -> None:
	entry = RedisStreams._decode_entry(
		"calmops:telemetry",
		"1700000000008-0",
		{"payload": "not-json"},
	)
	assert entry.event_id == ""
	assert entry.payload == {}


def test_database_url_has_no_credential_bearing_default(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	monkeypatch.delenv("DATABASE_URL")
	with pytest.raises(ValidationError):
		Settings(_env_file=None)


def test_fastapi_lifespan_starts_and_closes_redis(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_assert_isolated_endpoint()
	from app import main as main_module
	from app.core.config import settings

	monkeypatch.setattr(settings, "REDIS_ENABLED", True)
	monkeypatch.setattr(settings, "REDIS_URL", TEST_URL)
	monkeypatch.setattr(settings, "REDIS_USERNAME", "calmops_app")
	monkeypatch.setattr(settings, "REDIS_PASSWORD", None)
	monkeypatch.setattr(
		settings,
		"REDIS_PASSWORD_FILE",
		str(_secret_file(
			"CALMOPS_REDIS_TEST_PASSWORD_FILE",
			"app-password.txt",
		)),
	)
	if hasattr(main_module.app.state, "redis_streams"):
		delattr(main_module.app.state, "redis_streams")

	manager_instances: list[RedisConnectionManager] = []
	base_manager = main_module.RedisConnectionManager

	class TrackingManager(base_manager):
		def __init__(self, configuration: Settings) -> None:
			super().__init__(configuration)
			manager_instances.append(self)

	monkeypatch.setattr(main_module, "RedisConnectionManager", TrackingManager)

	async def exercise() -> None:
		async with main_module.app.router.lifespan_context(main_module.app):
			assert isinstance(
				main_module.app.state.redis_streams,
				RedisStreams,
			)
			assert await manager_instances[0].client.ping() is True
		assert manager_instances[0]._closed is True

	_run(exercise())
	delattr(main_module.app.state, "redis_streams")


def test_fastapi_lifespan_starts_without_redis_when_disabled(
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	_assert_isolated_endpoint()
	from app import main as main_module
	from app.core.config import settings

	monkeypatch.setattr(settings, "REDIS_ENABLED", False)
	if hasattr(main_module.app.state, "redis_streams"):
		delattr(main_module.app.state, "redis_streams")

	def unexpected_manager(_configuration: Settings) -> RedisConnectionManager:
		raise AssertionError("Redis client must not start when Redis is disabled.")

	monkeypatch.setattr(
		main_module,
		"RedisConnectionManager",
		unexpected_manager,
	)

	async def exercise() -> None:
		async with main_module.app.router.lifespan_context(main_module.app):
			assert not hasattr(main_module.app.state, "redis_streams")

	_run(exercise())
