from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.service import Service


def _payload(**values: Any) -> dict[str, Any]:
	return {
		"name": f"service-{uuid4()}",
		"description": "integration test service",
		"environment": "test",
		"container_name": f"container-{uuid4()}",
		**values,
	}


def test_create_and_retrieve_service(client: TestClient) -> None:
	response = client.post("/api/v1/services", json=_payload())

	assert response.status_code == 201
	created = response.json()
	assert created["is_active"] is True
	assert created["environment"] == "test"
	assert client.get(f"/api/v1/services/{created['id']}").json() == created


def test_duplicate_name_and_container_name_return_conflict(
	client: TestClient,
) -> None:
	payload = _payload()
	assert client.post("/api/v1/services", json=payload).status_code == 201

	duplicate_name = client.post(
		"/api/v1/services",
		json={**_payload(), "name": payload["name"]},
	)
	duplicate_container = client.post(
		"/api/v1/services",
		json={**_payload(), "container_name": payload["container_name"]},
	)

	assert duplicate_name.status_code == 409
	assert duplicate_container.status_code == 409


def test_list_services_paginates_and_reports_total(client: TestClient) -> None:
	for _ in range(3):
		response = client.post("/api/v1/services", json=_payload())
		assert response.status_code == 201

	first_page = client.get("/api/v1/services?limit=2&offset=0")
	second_page = client.get("/api/v1/services?limit=2&offset=2")

	assert first_page.status_code == 200
	assert len(first_page.json()["items"]) == 2
	assert first_page.json()["total"] == 3
	assert first_page.json()["limit"] == 2
	assert second_page.status_code == 200
	assert len(second_page.json()["items"]) == 1


def test_list_services_filters_by_active_and_environment(
	client: TestClient,
) -> None:
	services = [
		client.post(
			"/api/v1/services",
			json=_payload(environment="development"),
		).json(),
		client.post(
			"/api/v1/services",
			json=_payload(environment="development"),
		).json(),
		client.post(
			"/api/v1/services",
			json=_payload(environment="production"),
		).json(),
		client.post(
			"/api/v1/services",
			json=_payload(environment="production"),
		).json(),
	]
	for service in (services[1], services[3]):
		response = client.post(
			f"/api/v1/services/{service['id']}/deactivate"
		)
		assert response.status_code == 200

	inactive = client.get("/api/v1/services?is_active=false")
	production = client.get("/api/v1/services?environment=production")
	inactive_production = client.get(
		"/api/v1/services?is_active=false&environment=production"
	)

	assert inactive.status_code == 200
	assert inactive.json()["total"] == 2
	assert all(not item["is_active"] for item in inactive.json()["items"])
	assert production.status_code == 200
	assert production.json()["total"] == 2
	assert all(
		item["environment"] == "production"
		for item in production.json()["items"]
	)
	assert inactive_production.status_code == 200
	assert inactive_production.json()["total"] == 1
	assert inactive_production.json()["items"][0]["is_active"] is False
	assert inactive_production.json()["items"][0]["environment"] == "production"


def test_update_is_partial_and_clears_nullable_fields(
	client: TestClient,
) -> None:
	created = client.post("/api/v1/services", json=_payload()).json()
	updated_name = f"updated-{uuid4()}"

	response = client.patch(
		f"/api/v1/services/{created['id']}",
		json={
			"name": updated_name,
			"environment": "staging",
			"description": None,
			"container_name": None,
		},
	)

	assert response.status_code == 200
	updated = response.json()
	assert updated["name"] == updated_name
	assert updated["environment"] == "staging"
	assert updated["description"] is None
	assert updated["container_name"] is None


def test_update_duplicate_name_and_container_return_conflict(
	client: TestClient,
) -> None:
	first = client.post("/api/v1/services", json=_payload()).json()
	second = client.post("/api/v1/services", json=_payload()).json()

	duplicate_name = client.patch(
		f"/api/v1/services/{second['id']}",
		json={"name": first["name"]},
	)
	duplicate_container = client.patch(
		f"/api/v1/services/{second['id']}",
		json={"container_name": first["container_name"]},
	)

	assert duplicate_name.status_code == 409
	assert duplicate_container.status_code == 409


def test_deactivate_is_explicit_and_idempotent(client: TestClient) -> None:
	created = client.post("/api/v1/services", json=_payload()).json()
	path = f"/api/v1/services/{created['id']}/deactivate"

	first = client.post(path)
	second = client.post(path)

	assert first.status_code == 200
	assert first.json()["is_active"] is False
	assert second.status_code == 200
	assert second.json()["is_active"] is False


def test_missing_service_and_invalid_uuid_responses(
	client: TestClient,
) -> None:
	missing = client.get(f"/api/v1/services/{uuid4()}")
	invalid = client.get("/api/v1/services/not-a-uuid")

	assert missing.status_code == 404
	assert invalid.status_code == 422


@pytest.mark.parametrize(
	"payload",
	[
		{},
		{"name": "   "},
		{"name": "valid", "environment": None},
		{"name": "valid", "environment": "x" * 51},
		{"name": "valid", "is_active": False},
		{"name": "valid", "id": str(uuid4())},
		{"name": "x" * 151},
		{"name": "valid", "container_name": "x" * 151},
	],
)
def test_invalid_create_payload_returns_422(
	client: TestClient,
	payload: dict[str, object],
) -> None:
	response = client.post("/api/v1/services", json=payload)

	assert response.status_code == 422


def test_invalid_patch_fields_and_pagination_return_422(
	client: TestClient,
) -> None:
	created = client.post("/api/v1/services", json=_payload()).json()

	empty_patch = client.patch(f"/api/v1/services/{created['id']}", json={})
	immutable_patch = client.patch(
		f"/api/v1/services/{created['id']}",
		json={"is_active": False},
	)
	immutable_id = client.patch(
		f"/api/v1/services/{created['id']}",
		json={"id": str(uuid4())},
	)
	immutable_timestamp = client.patch(
		f"/api/v1/services/{created['id']}",
		json={"created_at": "2025-01-01T00:00:00Z"},
	)
	immutable_updated_timestamp = client.patch(
		f"/api/v1/services/{created['id']}",
		json={"updated_at": "2025-01-01T00:00:00Z"},
	)
	invalid_limit = client.get("/api/v1/services?limit=101")
	invalid_offset = client.get("/api/v1/services?offset=-1")
	invalid_active_filter = client.get("/api/v1/services?is_active=not-a-bool")
	empty_environment_filter = client.get("/api/v1/services?environment=")

	assert empty_patch.status_code == 422
	assert immutable_patch.status_code == 422
	assert immutable_id.status_code == 422
	assert immutable_timestamp.status_code == 422
	assert immutable_updated_timestamp.status_code == 422
	assert invalid_limit.status_code == 422
	assert invalid_offset.status_code == 422
	assert invalid_active_filter.status_code == 422
	assert empty_environment_filter.status_code == 422


def test_missing_service_cannot_be_updated_or_deactivated(
	client: TestClient,
) -> None:
	service_id = str(uuid4())

	updated = client.patch(
		f"/api/v1/services/{service_id}",
		json={"name": "missing-service"},
	)
	deactivated = client.post(f"/api/v1/services/{service_id}/deactivate")

	assert updated.status_code == 404
	assert deactivated.status_code == 404


def test_database_enforces_unique_name_and_container_constraints(
	client: TestClient,
	db_session: Session,
) -> None:
	payload = _payload()
	assert client.post("/api/v1/services", json=payload).status_code == 201

	db_session.add(
		Service(
			name=payload["name"],
			container_name=f"other-{uuid4()}",
		)
	)
	with pytest.raises(DBAPIError) as name_error:
		db_session.flush()
	db_session.rollback()
	assert name_error.value.orig.args[0]["C"] == "23505"

	db_session.add(
		Service(
			name=f"other-{uuid4()}",
			container_name=payload["container_name"],
		)
	)
	with pytest.raises(DBAPIError) as container_error:
		db_session.flush()
	db_session.rollback()
	assert container_error.value.orig.args[0]["C"] == "23505"


def test_openapi_and_existing_health_routes_are_preserved(
	client: TestClient,
) -> None:
	openapi = client.get("/openapi.json")
	root = client.get("/")
	health = client.get("/health")
	db_health = client.get("/api/v1/db-health")
	service_list_parameters = {
		parameter["name"]
		for parameter in openapi.json()["paths"]["/api/v1/services"]["get"][
			"parameters"
		]
	}

	assert openapi.status_code == 200
	assert "/api/v1/services" in openapi.json()["paths"]
	assert "/api/v1/services/{service_id}" in openapi.json()["paths"]
	assert "/api/v1/services/{service_id}/deactivate" in openapi.json()["paths"]
	assert {
		"limit",
		"offset",
		"is_active",
		"environment",
	} <= service_list_parameters
	assert root.status_code == 200
	assert health.status_code == 200
	assert db_health.status_code == 200
