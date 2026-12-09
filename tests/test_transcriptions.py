import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

_test_database_directory = tempfile.TemporaryDirectory()
_previous_database_url = os.environ.get("DATABASE_URL")
database_path = (Path(_test_database_directory.name) / "test.sqlite3").as_posix()
os.environ["DATABASE_URL"] = f"sqlite:///{database_path}"

try:
    from app.database import get_db
    from app.main import app
finally:
    if _previous_database_url is None:
        os.environ.pop("DATABASE_URL", None)
    else:
        os.environ["DATABASE_URL"] = _previous_database_url


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client
    from app.database import engine

    engine.dispose()
    _test_database_directory.cleanup()


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}


def test_health_returns_unavailable_when_database_fails(
    client: TestClient, monkeypatch
) -> None:
    class BrokenDatabase:
        def execute(self, _statement):
            raise SQLAlchemyError("database unavailable")

    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: BrokenDatabase())

    response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unavailable"}


def test_create_list_and_get_transcription(client: TestClient) -> None:
    created = client.post(
        "/api/transcriptions",
        json={"title": "Project meeting", "text": "Discuss deployment"},
    )
    assert created.status_code == 201
    record = created.json()

    listed = client.get("/api/transcriptions")
    fetched = client.get(f"/api/transcriptions/{record['id']}")

    assert any(item["id"] == record["id"] for item in listed.json())
    assert fetched.status_code == 200
    assert fetched.json()["text"] == "Discuss deployment"


def test_update_title_only_preserves_text(client: TestClient) -> None:
    created = client.post(
        "/api/transcriptions",
        json={"title": "Before edit", "text": "Keep this transcript"},
    )
    record_id = created.json()["id"]

    updated = client.put(
        f"/api/transcriptions/{record_id}",
        json={"title": "After edit"},
    )

    assert updated.status_code == 200
    assert updated.json()["title"] == "After edit"
    assert updated.json()["text"] == "Keep this transcript"


def test_empty_update_returns_422(client: TestClient) -> None:
    created = client.post(
        "/api/transcriptions",
        json={"title": "Empty update", "text": "Transcript"},
    )

    response = client.put(
        f"/api/transcriptions/{created.json()['id']}",
        json={},
    )

    assert response.status_code == 422


def test_delete_then_get_returns_404(client: TestClient) -> None:
    created = client.post(
        "/api/transcriptions",
        json={"title": "Delete me", "text": "Temporary transcript"},
    )
    record_id = created.json()["id"]

    deleted = client.delete(f"/api/transcriptions/{record_id}")
    fetched = client.get(f"/api/transcriptions/{record_id}")

    assert deleted.status_code == 204
    assert fetched.status_code == 404


def test_update_missing_id_returns_404(client: TestClient) -> None:
    response = client.put(
        "/api/transcriptions/999999",
        json={"title": "Missing record"},
    )

    assert response.status_code == 404


def test_search_is_case_insensitive_and_paginated(client: TestClient) -> None:
    first = client.post(
        "/api/transcriptions",
        json={"title": "Needle first", "text": "Searchable transcript"},
    ).json()
    second = client.post(
        "/api/transcriptions",
        json={"title": "Second entry", "text": "Needle in the body"},
    ).json()

    first_page = client.get(
        "/api/transcriptions",
        params={"q": "nEeDlE", "limit": 1, "offset": 0},
    )
    second_page = client.get(
        "/api/transcriptions",
        params={"q": "nEeDlE", "limit": 1, "offset": 1},
    )

    assert first_page.status_code == 200
    assert len(first_page.json()) == 1
    assert len(second_page.json()) == 1
    assert {first_page.json()[0]["id"], second_page.json()[0]["id"]} == {
        first["id"],
        second["id"],
    }
