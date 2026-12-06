import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.service import Service
from app.models.service_api_key import ServiceAPIKey
from app.models.telemetry import OutboxEvent, TelemetryEventKey
from app.schemas.telemetry import TelemetryBatch
from app.services.telemetry import ingest
from app.services.telemetry_auth import (
	CredentialProvisioningError,
	provision_service_key,
	verifier,
)
from app.repositories.telemetry import IdempotencyConflict


def _seed_credential(
	db_session: Session,
	*,
	active: bool = True,
	revoked: bool = False,
	expired: bool = False,
) -> tuple[Service, str, str]:
	service = Service(
		name=f"ingestion-{uuid.uuid4()}",
		environment="test",
		is_active=active,
	)
	db_session.add(service)
	db_session.flush()

	public_id = uuid.uuid4().hex
	secret = uuid.uuid4().hex * 2
	now = datetime.now(timezone.utc)
	created_at = now - timedelta(hours=2) if expired or revoked else now
	credential = ServiceAPIKey(
		public_key_id=public_id,
		service_id=service.id,
		tenant_id=service.tenant_id,
		verifier_hash=verifier(secret),
		created_at=created_at,
		expires_at=now - timedelta(minutes=1) if expired else None,
		revoked_at=now - timedelta(minutes=1) if revoked else None,
	)
	db_session.add(credential)
	db_session.flush()
	return service, public_id, secret


def _metric_batch(key: str, body: str = "started") -> dict[str, object]:
	return {
		"contract_version": "1.0",
		"events": [
			{
				"kind": "log",
				"idempotency_key": key,
				"event_time": "2026-01-01T00:00:00Z",
				"body": body,
			}
		],
	}


def test_telemetry_ingest_accepts_duplicate_and_conflict(
	client: TestClient,
	db_session: Session,
) -> None:
	_, public_id, secret = _seed_credential(db_session)
	headers = {"Authorization": f"Bearer co1.{public_id}.{secret}"}

	response = client.post(
		"/api/v1/telemetry/ingest",
		json=_metric_batch("duplicate-1"),
		headers=headers,
	)
	assert response.status_code == 202
	assert response.json()["accepted_count"] == 1

	# The HTTP fixture rolls back between requests; exercise repeat delivery
	# and idempotency conflicts against the same in-transaction identity.
	_, public_id, secret = _seed_credential(db_session)
	auth = f"Bearer co1.{public_id}.{secret}"
	first = ingest(
		db_session,
		auth,
		TelemetryBatch.model_validate(_metric_batch("service-duplicate")),
	)
	assert first.accepted_count == 1
	second = ingest(
		db_session,
		auth,
		TelemetryBatch.model_validate(_metric_batch("service-duplicate")),
	)
	assert second.duplicate_count == 1

	try:
		ingest(
			db_session,
			auth,
			TelemetryBatch.model_validate(
				_metric_batch("service-duplicate", "different payload")
			),
		)
	except IdempotencyConflict:
		pass
	else:
		raise AssertionError("conflicting idempotency payload did not raise")


def test_service_scoped_idempotency_allows_credential_rotation(
	db_session: Session,
) -> None:
	service, public_id, secret = _seed_credential(db_session)
	batch = TelemetryBatch.model_validate(
		_metric_batch("credential-rotation-retry")
	)
	first = ingest(
		db_session,
		f"Bearer co1.{public_id}.{secret}",
		batch,
	)

	rotated_secret = uuid.uuid4().hex * 2
	rotated = ServiceAPIKey(
		public_key_id=uuid.uuid4().hex,
		service_id=service.id,
		tenant_id=service.tenant_id,
		verifier_hash=verifier(rotated_secret),
	)
	db_session.add(rotated)
	db_session.flush()
	retry = ingest(
		db_session,
		f"Bearer co1.{rotated.public_key_id}.{rotated_secret}",
		batch,
	)

	assert retry.duplicate_count == 1
	assert retry.results[0].event_id == first.results[0].event_id
	persisted_key = db_session.get(
		TelemetryEventKey,
		first.results[0].event_id,
	)
	assert persisted_key is not None
	assert persisted_key.credential_id != rotated.id


def test_idempotency_keys_are_isolated_between_services(
	db_session: Session,
) -> None:
	first_service, first_public_id, first_secret = _seed_credential(db_session)
	other_service, other_public_id, other_secret = _seed_credential(db_session)
	batch = TelemetryBatch.model_validate(
		_metric_batch("service-isolation-key")
	)

	first = ingest(
		db_session,
		f"Bearer co1.{first_public_id}.{first_secret}",
		batch,
	)
	second = ingest(
		db_session,
		f"Bearer co1.{other_public_id}.{other_secret}",
		batch,
	)

	assert first_service.id != other_service.id
	assert first.accepted_count == 1
	assert second.accepted_count == 1
	assert first.results[0].event_id != second.results[0].event_id


def test_ingestion_conflict_rolls_back_all_new_events(
	db_session: Session,
) -> None:
	_, public_id, secret = _seed_credential(db_session)
	authorization = f"Bearer co1.{public_id}.{secret}"
	existing = _metric_batch("z-existing", "original")
	assert ingest(
		db_session,
		authorization,
		TelemetryBatch.model_validate(existing),
	).accepted_count == 1
	outbox_count = db_session.scalar(
		select(func.count(OutboxEvent.id))
	)

	batch = {
		"contract_version": "1.0",
		"events": [
			{
				"kind": "log",
				"idempotency_key": "a-new-event",
				"event_time": "2026-01-01T00:00:00Z",
				"body": "must roll back",
			},
			{
				"kind": "log",
				"idempotency_key": "z-existing",
				"event_time": "2026-01-01T00:00:00Z",
				"body": "conflicts",
			},
		],
	}
	with pytest.raises(IdempotencyConflict):
		ingest(
			db_session,
			authorization,
			TelemetryBatch.model_validate(batch),
		)

	new_event = db_session.scalar(
		select(TelemetryEventKey).where(
			TelemetryEventKey.idempotency_key == "a-new-event",
		)
	)
	assert new_event is None
	assert db_session.scalar(
		select(func.count(OutboxEvent.id))
	) == outbox_count


def test_telemetry_ingest_rejects_invalid_expired_revoked_and_inactive(
	client: TestClient,
	db_session: Session,
) -> None:
	valid_public_id = "f" * 32
	invalid = client.post(
		"/api/v1/telemetry/ingest",
		json=_metric_batch("invalid-credential"),
		headers={"Authorization": f"Bearer co1.{valid_public_id}.{uuid.uuid4().hex * 2}"},
	)
	assert invalid.status_code == 401

	for status_values in (
		{"expired": True},
		{"revoked": True},
		{"active": False},
	):
		_, public_id, secret = _seed_credential(
			db_session,
			**({"active": status_values["active"]} if "active" in status_values else {}),
			revoked=status_values.get("revoked", False),
			expired=status_values.get("expired", False),
		)
		response = client.post(
			"/api/v1/telemetry/ingest",
			json=_metric_batch(f"rejected-{uuid.uuid4()}"),
			headers={"Authorization": f"Bearer co1.{public_id}.{secret}"},
		)
		assert response.status_code == 401


def test_telemetry_ingest_rejects_trusted_identity_mutation(
	client: TestClient,
	db_session: Session,
) -> None:
	service, public_id, secret = _seed_credential(db_session)
	batch = _metric_batch("trusted-mutation")
	batch["events"][0]["resource_attributes"] = {
		"service.name": "forged-service",
		"tenant.id": "00000000-0000-4000-8000-000000000001",
	}
	response = client.post(
		"/api/v1/telemetry/ingest",
		json=batch,
		headers={"Authorization": f"Bearer co1.{public_id}.{secret}"},
	)
	assert response.status_code == 422
	assert service.is_active is True


def test_telemetry_ingest_enforces_native_body_limit(
	client: TestClient,
) -> None:
	response = client.post(
		"/api/v1/telemetry/ingest",
		content=b"x" * (1024 * 1024 + 1),
		headers={
			"Authorization": "Bearer co1." + "0" * 32 + "." + "0" * 64,
			"Content-Type": "application/json",
		},
	)
	assert response.status_code == 413


def test_ingestion_backpressure_preserves_retries_and_rejects_new_events(
	client: TestClient,
	db_session: Session,
	monkeypatch,
) -> None:
	_, public_id, secret = _seed_credential(db_session)
	authorization = f"Bearer co1.{public_id}.{secret}"
	batch = TelemetryBatch.model_validate(_metric_batch("backpressure-retry"))
	first = ingest(db_session, authorization, batch)
	assert first.accepted_count == 1

	monkeypatch.setattr(settings, "TELEMETRY_PENDING_OUTBOX_LIMIT", 1)
	outbox = db_session.scalar(
		select(OutboxEvent).where(
			OutboxEvent.event_id == first.results[0].event_id
		)
	)
	assert outbox is not None
	outbox.state = "published"
	outbox.published_at = datetime.now(timezone.utc)
	db_session.flush()
	retry = ingest(db_session, authorization, batch)
	assert retry.duplicate_count == 1

	response = client.post(
		"/api/v1/telemetry/ingest",
		json=_metric_batch("backpressure-new-event"),
		headers={"Authorization": authorization},
	)
	assert response.status_code == 503
	assert response.headers["Retry-After"] == "5"


def test_backpressure_exact_capacity_and_capacity_recovery(
	db_session: Session,
	monkeypatch,
) -> None:
	_, public_id, secret = _seed_credential(db_session)
	authorization = f"Bearer co1.{public_id}.{secret}"
	first = ingest(
		db_session,
		authorization,
		TelemetryBatch.model_validate(_metric_batch("capacity-first")),
	)
	monkeypatch.setattr(settings, "TELEMETRY_PENDING_OUTBOX_LIMIT", 2)

	second = ingest(
		db_session,
		authorization,
		TelemetryBatch.model_validate(_metric_batch("capacity-second")),
	)
	assert second.accepted_count == 1

	monkeypatch.setattr(settings, "TELEMETRY_PENDING_OUTBOX_LIMIT", 1)
	retried = ingest(
		db_session,
		authorization,
		TelemetryBatch.model_validate(_metric_batch("capacity-first")),
	)
	assert retried.duplicate_count == 1
	monkeypatch.setattr(settings, "TELEMETRY_PENDING_OUTBOX_LIMIT", 2)

	first_outbox = db_session.scalar(
		select(OutboxEvent).where(
			OutboxEvent.event_id == first.results[0].event_id
		)
	)
	assert first_outbox is not None
	first_outbox.state = "processed"
	first_outbox.processed_at = datetime.now(timezone.utc)
	db_session.flush()
	recovered = ingest(
		db_session,
		authorization,
		TelemetryBatch.model_validate(_metric_batch("capacity-recovered")),
	)
	assert recovered.accepted_count == 1


def test_controlled_credential_provisioning_stores_only_verifier() -> None:
	class ProvisioningSession:
		def __init__(self) -> None:
			self.parameters: dict[str, object] | None = None

		def scalar(self, statement, parameters):
			assert "calmops_provision_service_key" in str(statement)
			self.parameters = parameters
			return parameters["credential_id"]

	session = ProvisioningSession()
	service_id = uuid.uuid4()
	now = datetime.now(timezone.utc)
	provisioned = provision_service_key(
		session,
		service_id,
		now=now,
		expires_at=now + timedelta(days=1),
	)
	assert provisioned.credential_id == session.parameters["credential_id"]
	assert session.parameters["service_id"] == service_id
	assert session.parameters["public_id"] == provisioned.public_id
	secret = provisioned.bearer_token.rsplit(".", 1)[1]
	assert session.parameters["verifier_hash"] == verifier(secret)
	assert secret not in str(session.parameters["verifier_hash"])

	session.scalar = lambda _statement, _parameters: None
	with pytest.raises(CredentialProvisioningError):
		provision_service_key(session, service_id, now=now)
	with pytest.raises(CredentialProvisioningError):
		provision_service_key(
			ProvisioningSession(),
			service_id,
			now=now,
			expires_at=now,
		)
