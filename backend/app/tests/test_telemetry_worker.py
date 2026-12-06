import asyncio
from types import SimpleNamespace

from app.services import telemetry_worker


def test_worker_closes_redis_resources_on_graceful_stop(monkeypatch) -> None:
	events: list[str] = []

	class FakeManager:
		configuration = SimpleNamespace(socket_timeout_seconds=7)
		client = object()

		def __init__(self, _settings) -> None:
			pass

		async def connect(self) -> None:
			events.append("connect")

		async def close(self) -> None:
			events.append("close")

	monkeypatch.setattr(telemetry_worker.settings, "REDIS_ENABLED", True)
	monkeypatch.setattr(telemetry_worker, "RedisConnectionManager", FakeManager)
	stop = asyncio.Event()
	stop.set()

	asyncio.run(telemetry_worker.run_worker(stop))

	assert events == ["connect", "close"]
