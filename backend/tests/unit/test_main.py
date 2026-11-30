from fastapi.testclient import TestClient

from app.main import create_app


def test_lifespan_initializes_application_services() -> None:
    app = create_app()

    with TestClient(app) as client:
        assert client.get("/api/v1/health").status_code == 200
        assert hasattr(app.state, "cache_service")
        assert hasattr(app.state, "rfb_client")
        assert hasattr(app.state, "agent")


def test_payload_size_limit_rejects_oversized_content_length() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/v1/health",
        headers={"content-length": "600001"},
    )

    assert response.status_code == 413
    assert response.json() == {"detail": "Payload excede o limite máximo permitido."}
