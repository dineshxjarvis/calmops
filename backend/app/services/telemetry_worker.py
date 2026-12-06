"""Long-running telemetry outbox and stream worker."""

import asyncio
import logging
import signal
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.redis import RedisConnectionManager, RedisIntegrationError
from app.integrations.redis_streams import RedisStreams
from app.services.outbox_publisher import (
	DESTINATION,
	MAX_ATTEMPTS,
	publish_claimed_batch,
)
from app.services.reconciliation import (
	recover_published_events,
	recover_stale_leases,
)
from app.services.telemetry_processing import (
	consume_batch,
	consume_recovered_batch,
)

LOGGER = logging.getLogger(__name__)
CONSUMER_GROUP = "calmops-telemetry-consumer"
WORKER_POLL_SECONDS = 1
MAX_RECOVERY_IDLE_MS = 60_000


async def run_worker(stop: asyncio.Event) -> None:
	if not settings.REDIS_ENABLED:
		raise RuntimeError("Telemetry worker requires REDIS_ENABLED.")

	manager = RedisConnectionManager(settings)
	try:
		await manager.connect()
		streams = RedisStreams(
			manager.client,
			socket_timeout_seconds=manager.configuration.socket_timeout_seconds,
		)
		owner = uuid4()
		consumer = f"worker-{owner.hex}"
		recovery_cursor = "0-0"

		while not stop.is_set():
			try:
				with SessionLocal() as db:
					now = datetime.now(timezone.utc)
					recover_stale_leases(db, now, MAX_ATTEMPTS)
					await publish_claimed_batch(db, streams, owner, now)
					_, _, recovery_cursor = await consume_recovered_batch(
						db,
						streams,
						DESTINATION,
						CONSUMER_GROUP,
						consumer,
						start_id=recovery_cursor,
						min_idle_ms=MAX_RECOVERY_IDLE_MS,
					)
					await consume_batch(
						db,
						streams,
						DESTINATION,
						CONSUMER_GROUP,
						consumer,
						block_ms=1_000,
					)
					await recover_published_events(
						db,
						streams,
						DESTINATION,
						datetime.now(timezone.utc),
					)
			except RedisIntegrationError as error:
				LOGGER.warning(
					"Telemetry worker Redis operation failed (%s).",
					type(error).__name__,
				)
			except SQLAlchemyError as error:
				LOGGER.error(
					"Telemetry worker database operation failed (%s).",
					type(error).__name__,
				)

			try:
				await asyncio.wait_for(
					stop.wait(),
					timeout=WORKER_POLL_SECONDS,
				)
			except TimeoutError:
				pass
	finally:
		await manager.close()


def main() -> None:
	async def run() -> None:
		stop = asyncio.Event()
		loop = asyncio.get_running_loop()
		for handled_signal in (signal.SIGINT, signal.SIGTERM):
			try:
				loop.add_signal_handler(handled_signal, stop.set)
			except NotImplementedError:
				signal.signal(
					handled_signal,
					lambda *_: loop.call_soon_threadsafe(stop.set),
				)
		await run_worker(stop)

	asyncio.run(run())


if __name__ == "__main__":
	main()
