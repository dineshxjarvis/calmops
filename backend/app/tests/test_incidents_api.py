from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.incident import Incident


def _create_service(client: TestClient, *, active: bool = True) -> str:
	response = client.post(
		"/api/v1/services",
		json={
			"name": f"incident-service-{uuid4()}",
			"environment": "test",
		},
	)
	assert response.status_code == 201
	service_id = response.json()["id"]

	if not active:
		deactivated = client.post(
			f"/api/v1/services/{service_id}/deactivate"
		)
		assert deactivated.status_code == 200

	return service_id


def _incident_payload(service_id: str, **values: Any) -> dict[str, Any]:
	return {
		"service_id": service_id,
		"title": f"incident-{uuid4()}",
		"description": "integration test incident",
		**values,
	}


def test_create_incident_for_active_service_and_retrieve(
	client: TestClient,
) -> None:
	service_id = _create_service(client)
	response = client.post(
		"/api/v1/incidents",
		json=_incident_payload(service_id),
	)

	assert response.status_code == 201
	created = response.json()
	assert created["service_id"] == service_id
	assert created["severity"] == "medium"
	assert created["status"] == "open"
	assert created["id"]
	assert created["detected_at"]
	assert created["created_at"]
	assert created["resolved_at"] is None

	retrieved = client.get(f"/api/v1/incidents/{created['id']}")
	assert retrieved.status_code == 200
	assert retrieved.json() == created


def test_create_incident_rejects_inactive_service(
	client: TestClient,
) -> None:
	service_id = _create_service(client, active=False)

	response = client.post(
		"/api/v1/incidents",
		json=_incident_payload(service_id),
	)

	assert response.status_code == 409
	assert response.json()["detail"] == (
		"Incidents can only be created for active services"
	)


def test_create_incident_rejects_nonexistent_service(
	client: TestClient,
) -> None:
	response = client.post(
		"/api/v1/incidents",
		json=_incident_payload(str(uuid4())),
	)

	assert response.status_code == 404
	assert response.json()["detail"] == "Service not found"


def test_missing_incident_and_invalid_uuid_responses(
	client: TestClient,
) -> None:
	missing = client.get(f"/api/v1/incidents/{uuid4()}")
	invalid = client.get("/api/v1/incidents/not-a-uuid")
	invalid_service_filter = client.get(
		"/api/v1/incidents?service_id=not-a-uuid"
	)
	invalid_severity_filter = client.get("/api/v1/incidents?severity=urgent")
	invalid_status_filter = client.get("/api/v1/incidents?status=triaged")
	missing_service = client.get(
		f"/api/v1/incidents?service_id={uuid4()}"
	)

	assert missing.status_code == 404
	assert invalid.status_code == 422
	assert invalid_service_filter.status_code == 422
	assert invalid_severity_filter.status_code == 422
	assert invalid_status_filter.status_code == 422
	assert missing_service.status_code == 404


def test_incident_filters_combine_with_pagination(
	client: TestClient,
	db_session: Session,
) -> None:
	first_service_id = _create_service(client)
	second_service_id = _create_service(client)
	incidents = (
		(first_service_id, "low", "open"),
		(first_service_id, "high", "acknowledged"),
		(first_service_id, "high", "investigating"),
		(second_service_id, "high", "resolved"),
	)
	created_incidents: list[tuple[str, str]] = []
	for service_id, severity, incident_status in incidents:
		response = client.post(
			"/api/v1/incidents",
			json=_incident_payload(
				service_id,
				severity=severity,
			),
		)
		assert response.status_code == 201
		created_incidents.append(
			(response.json()["id"], incident_status)
		)

	for incident_id, incident_status in created_incidents:
		values: dict[str, Any] = {"status": incident_status}
		if incident_status == "resolved":
			values["resolved_at"] = datetime.now(timezone.utc)
		result = db_session.execute(
			update(Incident)
			.where(Incident.id == UUID(incident_id))
			.values(**values)
		)
		assert result.rowcount == 1
	# Commit the session's current savepoint so subsequent API queries can see
	# the seeded statuses. The fixture-owned outer transaction remains open and
	# is rolled back during fixture teardown.
	db_session.commit()

	by_service = client.get(
		f"/api/v1/incidents?service_id={first_service_id}"
	)
	by_severity = client.get("/api/v1/incidents?severity=high")
	by_status = client.get("/api/v1/incidents?status=open")
	combined = client.get(
		"/api/v1/incidents"
		f"?service_id={first_service_id}&severity=high&status=investigating"
	)
	page = client.get(
		f"/api/v1/incidents?service_id={first_service_id}&limit=1&offset=1"
	)

	assert by_service.status_code == 200
	assert by_service.json()["total"] == 3
	assert all(
		item["service_id"] == first_service_id
		for item in by_service.json()["items"]
	)
	assert by_severity.status_code == 200
	assert by_severity.json()["total"] == 3
	assert all(item["severity"] == "high" for item in by_severity.json()["items"])
	assert by_status.status_code == 200
	assert by_status.json()["total"] == 1
	assert by_status.json()["items"][0]["status"] == "open"
	assert combined.status_code == 200
	assert combined.json()["total"] == 1
	assert combined.json()["items"][0]["service_id"] == first_service_id
	assert page.status_code == 200
	assert len(page.json()["items"]) == 1
	assert page.json()["total"] == 3
	assert page.json()["limit"] == 1
	assert page.json()["offset"] == 1


@pytest.mark.parametrize(
	"overrides",
	[
		{"severity": "urgent"},
		{"status": "triaged"},
		{"status": "acknowledged"},
		{"status": "investigating"},
		{"status": "resolved"},
		{"status": "closed"},
		{"title": "   "},
		{"title": "x" * 251},
		{"fingerprint": "x" * 129},
		{"id": str(uuid4())},
		{"detected_at": "2025-01-01T00:00:00Z"},
		{"created_at": "2025-01-01T00:00:00Z"},
		{"resolved_at": "2025-01-01T00:00:00Z"},
	],
)
def test_invalid_incident_create_data_returns_422(
	client: TestClient,
	overrides: dict[str, Any],
) -> None:
	response = client.post(
		"/api/v1/incidents",
		json=_incident_payload(str(uuid4()), **overrides),
	)

	assert response.status_code == 422


def test_database_enforces_incident_service_foreign_key(
	db_session: Session,
) -> None:
	db_session.add(
		Incident(
			service_id=uuid4(),
			title=f"orphan-incident-{uuid4()}",
		)
	)
	with pytest.raises(DBAPIError) as error:
		db_session.flush()
	db_session.rollback()

	assert error.value.orig.args[0]["C"] == "23503"


def test_incident_routes_are_documented_in_openapi(
	client: TestClient,
) -> None:
	openapi = client.get("/openapi.json").json()
	paths = openapi["paths"]
	schemas = openapi["components"]["schemas"]

	assert "/api/v1/incidents" in paths
	assert "/api/v1/incidents/{incident_id}" in paths
	assert set(paths["/api/v1/incidents"]) == {"get", "post"}
	assert schemas["IncidentCreate"]["properties"]["status"]["const"] == "open"
	assert schemas["IncidentResponse"]["properties"]["severity"]["enum"] == [
		"low",
		"medium",
		"high",
		"critical",
	]
	assert schemas["IncidentResponse"]["properties"]["status"]["enum"] == [
		"open",
		"acknowledged",
		"investigating",
		"resolved",
		"closed",
	]
