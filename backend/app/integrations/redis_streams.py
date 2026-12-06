import json
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from math import isfinite
from typing import Any, TypeVar

from redis.asyncio import Redis
from redis.exceptions import (
	AuthenticationError,
	ConnectionError as RedisConnectionError,
	OutOfMemoryError,
	RedisError,
	ResponseError,
	TimeoutError as RedisTimeoutError,
)

from app.core.redis import (
	RedisAuthenticationError,
	RedisIntegrationError,
	RedisOperationError,
	RedisUnavailableError,
)

T = TypeVar("T")
MAX_BATCH_SIZE = 100
MAX_BLOCK_MS = 5_000


class RedisStreamError(RedisIntegrationError):
	"""Base class for sanitized stream errors."""


class RedisCapacityError(RedisStreamError):
	pass


class RedisPublicationOutcomeUnknown(RedisStreamError):
	pass


@dataclass(frozen=True)
class RedisEvent:
	event_id: str
	payload: Mapping[str, Any]

	def __post_init__(self) -> None:
		if not self.event_id.strip():
			raise ValueError("event_id must not be empty.")
		if not isinstance(self.payload, Mapping):
			raise ValueError("payload must be a mapping.")


@dataclass(frozen=True)
class StreamEntry:
	stream: str
	entry_id: str
	event_id: str
	payload: Mapping[str, Any]


@dataclass(frozen=True)
class PublishedEvent:
	event_id: str
	entry_id: str


@dataclass(frozen=True)
class PendingSummary:
	count: int
	minimum_entry_id: str | None
	maximum_entry_id: str | None


@dataclass(frozen=True)
class ClaimedBatch:
	next_start_id: str
	entries: tuple[StreamEntry, ...]
	deleted_entry_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class StreamDiagnostics:
	stream: Mapping[str, Any]
	groups: tuple[Mapping[str, Any], ...]
	consumers: Mapping[str, tuple[Mapping[str, Any], ...]]


def _validate_stream_name(name: str) -> None:
	if not name.startswith("calmops:"):
		raise ValueError("Stream names must use the calmops: prefix.")


def _validate_group_or_consumer(name: str, label: str) -> None:
	if not name or any(character.isspace() for character in name):
		raise ValueError(f"{label} must be a non-empty token.")


def _translate_redis_error(error: RedisError) -> RedisIntegrationError:
	if isinstance(error, AuthenticationError):
		return RedisAuthenticationError("Redis authentication failed.")
	if isinstance(error, OutOfMemoryError):
		return RedisCapacityError(
			"Redis memory capacity is exhausted; no events were evicted."
		)
	if isinstance(error, ResponseError):
		return RedisOperationError("Redis rejected the stream operation.")
	if isinstance(error, (RedisConnectionError, RedisTimeoutError)):
		return RedisUnavailableError("Redis is unavailable.")
	return RedisOperationError("Redis stream operation failed.")


class RedisStreams:
	def __init__(
		self,
		client: Redis,
		*,
		socket_timeout_seconds: float,
	) -> None:
		if not isfinite(socket_timeout_seconds) or socket_timeout_seconds <= 0:
			raise ValueError("socket_timeout_seconds must be finite and positive.")
		self._client = client
		self._socket_timeout_seconds = socket_timeout_seconds

	async def _execute(self, operation: Awaitable[T]) -> T:
		try:
			return await operation
		except RedisError as error:
			raise _translate_redis_error(error) from None

	async def publish(self, stream: str, event: RedisEvent) -> PublishedEvent:
		_validate_stream_name(stream)
		payload = json.dumps(
			event.payload,
			separators=(",", ":"),
			sort_keys=True,
			ensure_ascii=False,
			allow_nan=False,
		)
		try:
			entry_id = await self._client.xadd(
				stream,
				{"event_id": event.event_id, "payload": payload},
			)
		except AuthenticationError:
			raise RedisAuthenticationError(
				"Redis authentication failed."
			) from None
		except ResponseError as error:
			raise _translate_redis_error(error) from None
		except (RedisConnectionError, RedisTimeoutError):
			raise RedisPublicationOutcomeUnknown(
				"Redis publication outcome is unknown; inspect by event_id before retrying."
			) from None
		except RedisError as error:
			raise _translate_redis_error(error) from None
		return PublishedEvent(event_id=event.event_id, entry_id=str(entry_id))

	async def create_consumer_group(
		self,
		stream: str,
		group: str,
		start_id: str = "0-0",
	) -> bool:
		_validate_stream_name(stream)
		_validate_group_or_consumer(group, "group")
		try:
			await self._client.xgroup_create(
				stream,
				group,
				id=start_id,
				mkstream=True,
			)
			return True
		except ResponseError as error:
			if "BUSYGROUP" in str(error):
				return False
			raise _translate_redis_error(error) from None
		except RedisError as error:
			raise _translate_redis_error(error) from None

	async def read_group(
		self,
		stream: str,
		group: str,
		consumer: str,
		count: int = 10,
		block_ms: int = 1_000,
	) -> tuple[StreamEntry, ...]:
		_validate_stream_name(stream)
		_validate_group_or_consumer(group, "group")
		_validate_group_or_consumer(consumer, "consumer")
		if not 1 <= count <= MAX_BATCH_SIZE:
			raise ValueError(f"count must be between 1 and {MAX_BATCH_SIZE}.")
		if not 1 <= block_ms <= MAX_BLOCK_MS:
			raise ValueError(f"block_ms must be between 1 and {MAX_BLOCK_MS}.")
		if block_ms >= self._socket_timeout_seconds * 1_000:
			raise ValueError(
				"block_ms must be shorter than the configured Redis socket timeout."
			)

		result = await self._execute(
			self._client.xreadgroup(
				group,
				consumer,
				{stream: ">"},
				count=count,
				block=block_ms,
				noack=False,
			)
		)
		entries: list[StreamEntry] = []
		for result_stream, messages in result or ():
			for entry_id, fields in messages:
				entries.append(self._decode_entry(result_stream, entry_id, fields))
		return tuple(entries)

	async def acknowledge(
		self,
		stream: str,
		group: str,
		*entry_ids: str,
	) -> int:
		_validate_stream_name(stream)
		_validate_group_or_consumer(group, "group")
		if not entry_ids:
			raise ValueError("At least one stream entry ID is required.")
		return await self._execute(self._client.xack(stream, group, *entry_ids))

	async def pending(self, stream: str, group: str) -> PendingSummary:
		_validate_stream_name(stream)
		_validate_group_or_consumer(group, "group")
		result = await self._execute(self._client.xpending(stream, group))
		return PendingSummary(
			count=int(result["pending"]),
			minimum_entry_id=result["min"],
			maximum_entry_id=result["max"],
		)

	async def recover_abandoned(
		self,
		stream: str,
		group: str,
		consumer: str,
		min_idle_ms: int,
		start_id: str = "0-0",
		count: int = 10,
	) -> ClaimedBatch:
		_validate_stream_name(stream)
		_validate_group_or_consumer(group, "group")
		_validate_group_or_consumer(consumer, "consumer")
		if min_idle_ms < 0:
			raise ValueError("min_idle_ms must not be negative.")
		if not 1 <= count <= MAX_BATCH_SIZE:
			raise ValueError(f"count must be between 1 and {MAX_BATCH_SIZE}.")
		result = await self._execute(
			self._client.xautoclaim(
				stream,
				group,
				consumer,
				min_idle_time=min_idle_ms,
				start_id=start_id,
				count=count,
			)
		)
		next_start_id, messages, deleted_ids = result
		entries = tuple(
			self._decode_entry(stream, entry_id, fields)
			for entry_id, fields in messages
		)
		return ClaimedBatch(
			next_start_id=str(next_start_id),
			entries=entries,
			deleted_entry_ids=tuple(str(entry_id) for entry_id in deleted_ids),
		)

	async def diagnostics(
		self,
		stream: str,
	) -> StreamDiagnostics:
		_validate_stream_name(stream)
		stream_info = await self._execute(self._client.xinfo_stream(stream))
		groups = await self._execute(self._client.xinfo_groups(stream))
		consumers: dict[str, tuple[Mapping[str, Any], ...]] = {}
		for group_info in groups:
			group_name = str(group_info["name"])
			group_consumers = await self._execute(
				self._client.xinfo_consumers(stream, group_name)
			)
			consumers[group_name] = tuple(group_consumers)
		return StreamDiagnostics(
			stream=stream_info,
			groups=tuple(groups),
			consumers=consumers,
		)

	@staticmethod
	def _decode_entry(
		stream: str,
		entry_id: str,
		fields: Mapping[str, str],
	) -> StreamEntry:
		event_id = fields.get("event_id", "")
		if not isinstance(event_id, str):
			event_id = ""

		def reject_non_finite(value: str) -> None:
			raise ValueError(f"non-finite JSON value: {value}")

		try:
			raw_payload = fields.get("payload")
			payload = (
				json.loads(raw_payload, parse_constant=reject_non_finite)
				if isinstance(raw_payload, str)
				else None
			)
		except (json.JSONDecodeError, ValueError):
			payload = None
		if not isinstance(payload, dict):
			payload = {}
		return StreamEntry(
			stream=str(stream),
			entry_id=str(entry_id),
			event_id=event_id,
			payload=payload,
		)
