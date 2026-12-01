from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.evidence import Evidence
from app.schemas.evidence import EvidenceCreate


def _create_incident(client: TestClient) -> str:
	service_response = client.post(
		"/api/v1/services",
		json={
			"name": f"evidence-service-{uuid4()}",
			"environment": "test",
		},
	)
	assert service_response.status_code == 201

	incident_response = client.post(
		"/api/v1/incidents",
		json={
			"service_id": service_response.json()["id"],
			"title": f"evidence-incident-{uuid4()}",
		},
	)
	assert incident_response.status_code == 201
	return incident_response.json()["id"]


def _evidence_payload(**values: Any) -> dict[str, Any]:
	return {
		"evidence_type": "log",
		"source": "integration-test",
		"content": "Observed test event",
		"metadata_json": {"component": "api", "attempt": 1},
		**values,
	}


def test_create_and_list_evidence(client: TestClient) -> None:
	incident_id = _create_incident(client)
	payload = _evidence_payload(content="  Observed test event\n")

	created_response = client.post(
		f"/api/v1/incidents/{incident_id}/evidence",
		json=payload,
	)

	assert created_response.status_code == 201
	created = created_response.json()
	assert created["incident_id"] == incident_id
	assert created["evidence_type"] == payload["evidence_type"]
	assert created["source"] == payload["source"]
	assert created["content"] == payload["content"]
	assert created["metadata_json"] == payload["metadata_json"]
	assert created["id"]
	assert created["collected_at"]

	list_response = client.get(
		f"/api/v1/incidents/{incident_id}/evidence"
	)
	assert list_response.status_code == 200
	assert list_response.json()["total"] == 1
	assert list_response.json()["items"] == [created]


def test_create_evidence_with_null_content(client: TestClient) -> None:
	incident_id = _create_incident(client)
	response = client.post(
		f"/api/v1/incidents/{incident_id}/evidence",
		json=_evidence_payload(content=None),
	)

	assert response.status_code == 201
	assert response.json()["content"] is None


def test_list_multiple_evidence_with_pagination(
	client: TestClient,
) -> None:
	incident_id = _create_incident(client)
	created_ids = set()
	for index in range(3):
		response = client.post(
			f"/api/v1/incidents/{incident_id}/evidence",
			json=_evidence_payload(content=f"event-{index}"),
		)
		assert response.status_code == 201
		created_ids.add(response.json()["id"])

	first_page = client.get(
		f"/api/v1/incidents/{incident_id}/evidence?limit=2&offset=0"
	)
	second_page = client.get(
		f"/api/v1/incidents/{incident_id}/evidence?limit=2&offset=2"
	)

	assert first_page.status_code == 200
	assert first_page.json()["total"] == 3
	assert len(first_page.json()["items"]) == 2
	assert first_page.json()["limit"] == 2
	assert first_page.json()["offset"] == 0
	assert second_page.status_code == 200
	assert second_page.json()["total"] == 3
	assert len(second_page.json()["items"]) == 1
	assert {
		item["id"]
		for item in first_page.json()["items"] + second_page.json()["items"]
	} == created_ids


def test_empty_evidence_list(client: TestClient) -> None:
	incident_id = _create_incident(client)

	response = client.get(
		f"/api/v1/incidents/{incident_id}/evidence"
	)

	assert response.status_code == 200
	assert response.json()["items"] == []
	assert response.json()["total"] == 0


def test_missing_incident_returns_404_and_invalid_uuid_returns_422(
	client: TestClient,
) -> None:
	missing_id = str(uuid4())
	missing_post = client.post(
		f"/api/v1/incidents/{missing_id}/evidence",
		json=_evidence_payload(),
	)
	missing_get = client.get(
		f"/api/v1/incidents/{missing_id}/evidence"
	)
	invalid_post = client.post(
		"/api/v1/incidents/not-a-uuid/evidence",
		json=_evidence_payload(),
	)
	invalid_get = client.get(
		"/api/v1/incidents/not-a-uuid/evidence"
	)

	assert missing_post.status_code == 404
	assert missing_post.json()["detail"] == "Incident not found"
	assert missing_get.status_code == 404
	assert missing_get.json()["detail"] == "Incident not found"
	assert invalid_post.status_code == 422
	assert invalid_get.status_code == 422


@pytest.mark.parametrize(
	"payload",
	[
		{},
		{"evidence_type": "log"},
		{"source": "integration-test"},
	],
)
def test_missing_required_fields_returns_422(
	client: TestClient,
	payload: dict[str, Any],
) -> None:
	incident_id = _create_incident(client)

	response = client.post(
		f"/api/v1/incidents/{incident_id}/evidence",
		json=payload,
	)

	assert response.status_code == 422


@pytest.mark.parametrize(
	"overrides",
	[
		{"evidence_type": ""},
		{"evidence_type": "x" * 51},
		{"source": "   "},
		{"source": "x" * 151},
		{"content": ""},
		{"content": " \t "},
		{"content": "x" * 100_001},
		{"metadata_json": []},
		{"metadata_json": None},
		{"metadata_json": {"large": "x" * 65_537}},
		{"id": str(uuid4())},
		{"incident_id": str(uuid4())},
		{"collected_at": "2025-01-01T00:00:00Z"},
	],
)
def test_invalid_evidence_payload_returns_422(
	client: TestClient,
	overrides: dict[str, Any],
) -> None:
	incident_id = _create_incident(client)

	response = client.post(
		f"/api/v1/incidents/{incident_id}/evidence",
		json=_evidence_payload(**overrides),
	)

	assert response.status_code == 422


def test_non_finite_metadata_value_is_rejected_by_schema() -> None:
	with pytest.raises(ValidationError):
		EvidenceCreate.model_validate(
			{
				"evidence_type": "log",
				"source": "integration-test",
				"metadata_json": {"non_finite": float("nan")},
			}
		)


def test_database_enforces_evidence_incident_foreign_key(
	db_session: Session,
) -> None:
	db_session.add(
		Evidence(
			incident_id=uuid4(),
			evidence_type="log",
			source="foreign-key-test",
		)
	)
	with pytest.raises(DBAPIError) as error:
		db_session.flush()
	db_session.rollback()

	assert error.value.orig.args[0]["C"] == "23503"


def test_evidence_routes_are_documented_in_openapi(
	client: TestClient,
) -> None:
	openapi = client.get("/openapi.json").json()
	path = "/api/v1/incidents/{incident_id}/evidence"
	schemas = openapi["components"]["schemas"]

	assert path in openapi["paths"]
	assert set(openapi["paths"][path]) == {"get", "post"}
	assert set(schemas["EvidenceCreate"]["required"]) == {
		"evidence_type",
		"source",
	}
	assert "id" not in schemas["EvidenceCreate"]["properties"]
	assert "incident_id" not in schemas["EvidenceCreate"]["properties"]
	assert "collected_at" not in schemas["EvidenceCreate"]["properties"]
