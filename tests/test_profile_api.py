"""JWT and real-PostgreSQL coverage for the Core Profile HTTP contract."""

import logging
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support import ADMIN_SCOPES, FULL_USER_SCOPES, auth_headers

pytestmark = [pytest.mark.integration, pytest.mark.db]
_BASIC = "/api/v1/profile/basic"
_PREFERENCES = "/api/v1/profile/preferences"


def _auth(user_id: str = "alice", scopes: list[str] | None = None) -> dict[str, str]:
    return auth_headers(user_id, scopes or FULL_USER_SCOPES)


def test_basic_api_supports_empty_read_partial_upsert_and_explicit_clear(jwt_client: TestClient) -> None:
    """Basic HTTP state is typed, current, and independent for each verified user."""
    empty = jwt_client.get(_BASIC, headers=_auth())
    assert empty.status_code == 200
    assert empty.json()["response_detail"] == "auto"
    assert empty.json()["measurement_units"] == "metric"
    assert empty.json()["created_at"] is None
    assert "user_id" not in empty.json()

    updated = jwt_client.patch(
        _BASIC,
        headers=_auth(),
        json={
            "preferred_name": "Alice",
            "birth_date": "1990-01-02",
            "sex": "female",
            "location": "Shanghai",
            "timezone": "Asia/Shanghai",
            "biography": "Private biography",
            "language": "zh-CN",
            "response_detail": "detailed",
            "measurement_units": "metric",
        },
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["preferred_name"] == "Alice"
    assert updated.json()["created_at"] is not None
    assert "user_id" not in updated.json()

    cleared = jwt_client.patch(_BASIC, headers=_auth(), json={"biography": None})
    assert cleared.status_code == 200
    assert cleared.json()["biography"] is None
    assert cleared.json()["preferred_name"] == "Alice"
    assert cleared.json()["location"] == "Shanghai"

    assert jwt_client.get(_BASIC, headers=_auth("bob")).json()["preferred_name"] is None
    admin = jwt_client.get(_BASIC, headers=_auth("operator", ADMIN_SCOPES))
    assert admin.status_code == 200
    assert admin.json()["preferred_name"] is None


def test_preference_api_crud_is_bounded_and_self_scoped(jwt_client: TestClient) -> None:
    """Users can inspect and correct only their own independent preference entries."""
    created = jwt_client.post(
        _PREFERENCES,
        headers=_auth(),
        json={"category": "book", "subject": "  The Expanse  ", "sentiment": "like", "note": "Science fiction"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["subject"] == "The Expanse"
    assert "user_id" not in body
    assert "normalized_subject" not in body
    preference_id = body["id"]

    duplicate = jwt_client.post(
        _PREFERENCES,
        headers=_auth(),
        json={"category": "book", "subject": "THE EXPANSE", "sentiment": "dislike"},
    )
    assert duplicate.status_code == 409

    listed = jwt_client.get(f"{_PREFERENCES}?category=book&sentiment=like&limit=1&offset=0", headers=_auth())
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert [row["id"] for row in listed.json()["items"]] == [preference_id]
    assert jwt_client.get(_PREFERENCES, headers=_auth("bob")).json()["total"] == 0

    updated = jwt_client.patch(f"{_PREFERENCES}/{preference_id}", headers=_auth(), json={"sentiment": "dislike", "note": None})
    assert updated.status_code == 200
    assert updated.json()["sentiment"] == "dislike"
    assert updated.json()["note"] is None

    for user_id, scopes in (("bob", FULL_USER_SCOPES), ("operator", ADMIN_SCOPES)):
        foreign_patch = jwt_client.patch(f"{_PREFERENCES}/{preference_id}", headers=_auth(user_id, scopes), json={"note": "foreign"})
        foreign_delete = jwt_client.delete(f"{_PREFERENCES}/{preference_id}", headers=_auth(user_id, scopes))
        assert foreign_patch.status_code == 404
        assert foreign_delete.status_code == 404
        assert foreign_patch.json() == foreign_delete.json() == {"detail": "preference not found"}

    assert jwt_client.delete(f"{_PREFERENCES}/{preference_id}", headers=_auth()).status_code == 204
    assert jwt_client.get(_PREFERENCES, headers=_auth()).json()["total"] == 0


def test_profile_api_rejects_missing_internal_and_payload_supplied_identity(jwt_client: TestClient) -> None:
    """No unauthenticated, internal-service, or payload identity can write a personal profile."""
    assert jwt_client.get(_BASIC).status_code == 401
    internal_token = cast(FastAPI, jwt_client.app).state.internal_service_token
    assert internal_token
    internal = jwt_client.patch(_BASIC, headers={"Authorization": f"Bearer {internal_token}"}, json={"preferred_name": "Internal"})
    assert internal.status_code == 403

    spoofed = jwt_client.post(
        _PREFERENCES,
        headers=_auth(),
        json={"category": "book", "subject": "Example", "sentiment": "like", "user_id": "bob"},
    )
    assert spoofed.status_code == 422
    assert jwt_client.get(_PREFERENCES, headers=_auth("bob")).json()["total"] == 0


def test_profile_validation_errors_do_not_reflect_sensitive_input(jwt_client: TestClient) -> None:
    """422 responses retain field locations but omit raw profile and preference values."""
    biography_sentinel = "private-biography-sentinel"
    response = jwt_client.patch(_BASIC, headers=_auth(), json={"biography": biography_sentinel + "x" * 5000})
    assert response.status_code == 422
    assert biography_sentinel not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "biography"]
    assert "input" not in response.json()["detail"][0]

    category_sentinel = "private-category-sentinel"
    response = jwt_client.post(
        _PREFERENCES,
        headers=_auth(),
        json={"category": category_sentinel, "subject": "private-subject-sentinel", "sentiment": "like"},
    )
    assert response.status_code == 422
    assert category_sentinel not in response.text
    assert "private-subject-sentinel" not in response.text
    assert jwt_client.get(f"{_PREFERENCES}?limit=201", headers=_auth()).status_code == 422


def test_profile_mutation_logs_exclude_private_values(jwt_client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    """Handled audit events contain ids and operation metadata, never profile content."""
    caplog.set_level(logging.INFO, logger="spectres.profile.api")
    created = jwt_client.post(
        _PREFERENCES,
        headers=_auth(),
        json={"category": "book", "subject": "private-subject-sentinel", "sentiment": "like", "note": "private-note-sentinel"},
    )
    assert created.status_code == 201
    preference_id = created.json()["id"]
    assert jwt_client.delete(f"{_PREFERENCES}/{preference_id}", headers=_auth()).status_code == 204

    events = {getattr(record, "event", None) for record in caplog.records}
    assert "profile_preference_created" in events
    assert "profile_preference_deleted" in events
    assert "private-subject-sentinel" not in caplog.text
    assert "private-note-sentinel" not in caplog.text
