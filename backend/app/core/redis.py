import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import SecretStr
from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import (
	AuthenticationError,
	ConnectionError as RedisConnectionError,
	RedisError,
	TimeoutError as RedisTimeoutError,
)

from app.core.config import Settings, settings


class RedisIntegrationError(Exception):
	"""Base class for sanitized Redis integration errors."""


class RedisConfigurationError(RedisIntegrationError):
	pass


class RedisAuthenticationError(RedisIntegrationError):
	pass


class RedisUnavailableError(RedisIntegrationError):
	pass


class RedisOperationError(RedisIntegrationError):
	pass


def _is_valid_host(host: str) -> bool:
	try:
		ipaddress.ip_address(host)
		return True
	except ValueError:
		pass

	try:
		ascii_host = host.encode("idna").decode("ascii").rstrip(".")
	except UnicodeError:
		return False
	if not ascii_host or len(ascii_host) > 253:
		return False
	return all(
		1 <= len(label) <= 63
		and label[0].isalnum()
		and label[-1].isalnum()
		and all(character.isalnum() or character == "-" for character in label)
		for label in ascii_host.split(".")
	)


def _validate_redis_url(url: str) -> None:
	try:
		parsed_url = urlsplit(url)
		host = parsed_url.hostname
		port = parsed_url.port
	except ValueError:
		raise RedisConfigurationError("Redis URL is invalid.") from None

	if (
		parsed_url.scheme not in ("redis", "rediss")
		or not host
		or not _is_valid_host(host)
		or parsed_url.username is not None
		or parsed_url.password is not None
		or parsed_url.query
		or parsed_url.fragment
		or "?" in url
		or "#" in url
		or parsed_url.path not in ("", "/0")
		or parsed_url.netloc.endswith(":")
		or (port is not None and not 1 <= port <= 65535)
	):
		raise RedisConfigurationError(
			"Redis URL must have a valid host and port, select database 0, "
			"and contain no credentials or query parameters."
		)


@dataclass(frozen=True)
class RedisConnectionConfig:
	url: str
	username: str
	password: SecretStr
	connect_timeout_seconds: float
	socket_timeout_seconds: float
	health_check_interval_seconds: int
	max_connections: int

	@classmethod
	def from_settings(cls, configuration: Settings) -> "RedisConnectionConfig":
		password = configuration.REDIS_PASSWORD
		if not password:
			credential_path = configuration.REDIS_PASSWORD_FILE
			if not credential_path:
				local_app_data = os.environ.get("LOCALAPPDATA")
				if local_app_data:
					credential_path = str(
						Path(local_app_data)
						/ "CalmOps"
						/ "redis"
						/ "development"
						/ "app-password.txt"
					)
			if not credential_path:
				raise RedisConfigurationError(
					"Redis ACL credential file is not configured."
				)
			try:
				password = SecretStr(
					Path(credential_path).read_text(encoding="utf-8").strip()
				)
			except OSError:
				raise RedisConfigurationError(
					"Redis ACL credential file could not be read."
				) from None
		if (
			not configuration.REDIS_USERNAME
			or not password.get_secret_value()
		):
			raise RedisConfigurationError(
				"Redis ACL username and password are required."
			)
		_validate_redis_url(configuration.REDIS_URL)
		return cls(
			url=configuration.REDIS_URL,
			username=configuration.REDIS_USERNAME,
			password=password,
			connect_timeout_seconds=configuration.REDIS_CONNECT_TIMEOUT_SECONDS,
			socket_timeout_seconds=configuration.REDIS_SOCKET_TIMEOUT_SECONDS,
			health_check_interval_seconds=(
				configuration.REDIS_HEALTH_CHECK_INTERVAL_SECONDS
			),
			max_connections=configuration.REDIS_MAX_CONNECTIONS,
		)


class RedisConnectionManager:
	def __init__(
		self,
		configuration: Settings = settings,
	) -> None:
		self.configuration = RedisConnectionConfig.from_settings(configuration)
		self.pool = ConnectionPool.from_url(
			self.configuration.url,
			username=self.configuration.username,
			password=self.configuration.password.get_secret_value(),
			socket_connect_timeout=self.configuration.connect_timeout_seconds,
			socket_timeout=self.configuration.socket_timeout_seconds,
			health_check_interval=self.configuration.health_check_interval_seconds,
			max_connections=self.configuration.max_connections,
			retry=Retry(NoBackoff(), 0),
			decode_responses=True,
		)
		self.client = Redis(connection_pool=self.pool)
		self._closed = False

	async def connect(self) -> None:
		try:
			healthy = await self.client.ping()
			if not healthy:
				await self.close()
				raise RedisUnavailableError("Redis health check did not succeed.")
		except AuthenticationError:
			await self.close()
			raise RedisAuthenticationError(
				"Redis authentication failed."
			) from None
		except (RedisConnectionError, RedisTimeoutError):
			await self.close()
			raise RedisUnavailableError(
				"Redis health check is unavailable."
			) from None
		except RedisError:
			await self.close()
			raise RedisOperationError(
				"Redis health check failed."
			) from None

	async def close(self) -> None:
		if self._closed:
			return
		self._closed = True
		try:
			await self.client.aclose()
		finally:
			await self.pool.aclose()
