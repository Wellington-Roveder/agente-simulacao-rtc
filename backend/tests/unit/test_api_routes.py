from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.routes import (
    _successful_calculation_result,
    get_agent,
    get_cache_service,
    get_rfb_client,
)
from app.core.config import Settings
from app.core.errors import LLMProviderError
from app.main import create_app
from app.services.openai_agent import AgentResponse


@pytest.mark.parametrize(
    "execution",
    [
        {"tool": "simular_regime_regular", "output": {"erro_execucao": "falhou"}},
        {"tool": "simular_regime_regular", "output": {"objetos": None}},
        {"tool": "simular_regime_regular", "output": {"objetos": []}},
        {"tool": "simular_regime_regular", "output": {"objetos": [None]}},
        {
            "tool": "simular_regime_regular",
            "output": {"objetos": [{"estadoItem": "INCONSISTENCIA_ENTRADA"}]},
        },
        {"tool": "buscar_enquadramento_fiscal", "output": {"objetos": [{}]}},
        {"tool": "simular_regime_regular", "output": "invalid"},
    ],
)
def test_successful_calculation_result_rejects_invalid_outputs(
    execution: dict,
) -> None:
    assert _successful_calculation_result([execution]) is None


def test_successful_calculation_result_uses_latest_valid_calculation() -> None:
    earlier = {"objetos": [{"estadoItem": "CALCULADO"}]}
    later = {"objetos": [{"estadoItem": "INCONSISTENCIA_ENTRADA"}]}

    result = _successful_calculation_result(
        [
            {"tool": "simular_regime_regular", "output": earlier},
            {"tool": "simular_simples_nacional", "output": later},
        ]
    )

    assert result == {"tool": "simular_regime_regular", "data": earlier}


def test_production_app_disables_api_documentation(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(environment="production"),
    )

    app = create_app()

    assert isinstance(app, FastAPI)
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None


def test_nonproduction_app_keeps_api_documentation(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(environment="development"),
    )

    app = create_app()

    assert app.docs_url == "/docs"
    assert app.redoc_url == "/redoc"
    assert app.openapi_url == "/openapi.json"


def test_chat_endpoint_returns_agent_response() -> None:
    app = create_app()
    mock_agent = AsyncMock()
    mock_agent.process_message.return_value = AgentResponse(
        reply="Tabela de enquadramento fiscal.",
        session_id="a" * 32,
        in_scope=True,
        pii_redacted_count=1,
        tool_executions=[
            {
                "tool": "buscar_enquadramento_fiscal",
                "output": {"regime": "REGIME_REGULAR"},
            }
        ],
        fiscal_candidates=[
            {
                "label": "NBS 122011200 • CST 200 • cClassTrib 200028",
                "description": "Educação online",
                "confirmation_prompt": "Confirmo o enquadramento.",
            }
        ],
    )

    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    mock_cache.get_session.return_value = None

    app.dependency_overrides[get_agent] = lambda: mock_agent
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    client = TestClient(app)
    resp = client.post("/api/v1/chat", json={"message": "Simule curso de 1000 reais"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == "a" * 32
    assert data["pii_redacted_count"] == 1
    assert data["tools_used"] == [
        {"tool": "buscar_enquadramento_fiscal", "status": "ok"}
    ]
    assert data["fiscal_candidates"] == [
        {
            "label": "NBS 122011200 • CST 200 • cClassTrib 200028",
            "description": "Educação online",
            "confirmation_prompt": "Confirmo o enquadramento.",
        }
    ]


def test_chat_endpoint_returns_raw_successful_calculation() -> None:
    app = create_app()
    output = {
        "objetos": [
            {
                "nObj": 1,
                "estadoItem": "CALCULO_SIMULADO",
                "tribCalc": {"IBSCBS": {"gIBSCBS": {"vCBS": "42.24"}}},
            }
        ],
        "total": {"tribCalc": {"IBSCBSTot": {"gCBS": {"vCBS": "42.24"}}}},
    }
    mock_agent = AsyncMock()
    mock_agent.process_message.return_value = AgentResponse(
        reply="Simulação concluída.",
        session_id="b" * 32,
        in_scope=True,
        tool_executions=[
            {"tool": "simular_regime_regular", "output": output},
        ],
    )
    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    mock_cache.get_session.return_value = None
    app.dependency_overrides[get_agent] = lambda: mock_agent
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    response = TestClient(app).post(
        "/api/v1/chat", json={"message": "Simule com as alíquotas informadas"}
    )

    assert response.status_code == 200
    assert response.json()["calculation_result"] == {
        "tool": "simular_regime_regular",
        "data": output,
    }


def test_chat_endpoint_reuses_only_an_existing_session() -> None:
    app = create_app()
    session_id = "12345678123446789234567812345678"
    mock_agent = AsyncMock()
    mock_agent.process_message.return_value = AgentResponse(
        reply="Continuação",
        session_id=session_id,
        in_scope=True,
    )
    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    mock_cache.get_session.return_value = {"messages": []}
    app.dependency_overrides[get_agent] = lambda: mock_agent
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    response = TestClient(app).post(
        "/api/v1/chat",
        json={"message": "Simule CBS", "session_id": session_id},
    )

    assert response.status_code == 200
    assert response.json()["session_id"] == session_id
    mock_agent.process_message.assert_awaited_once_with(
        session_id=session_id,
        user_message="Simule CBS",
    )


def test_chat_endpoint_returns_429_when_rate_limited() -> None:
    app = create_app()
    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = False
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    client = TestClient(app)
    resp = client.post("/api/v1/chat", json={"message": "Simule curso"})

    assert resp.status_code == 429


def test_chat_endpoint_returns_502_on_llm_provider_error() -> None:
    app = create_app()
    mock_agent = AsyncMock()
    mock_agent.process_message.side_effect = LLMProviderError("Timeout no provedor")

    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True

    app.dependency_overrides[get_agent] = lambda: mock_agent
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    client = TestClient(app)
    resp = client.post("/api/v1/chat", json={"message": "Simule curso"})

    assert resp.status_code == 502


def test_health_and_readiness_endpoints() -> None:
    app = create_app()
    mock_cache = AsyncMock()
    mock_cache.ping.return_value = True
    app.dependency_overrides[get_cache_service] = lambda: mock_cache
    client = TestClient(app)

    assert client.get("/api/v1/health").json() == {"status": "ok"}
    ready = client.get("/api/v1/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "redis": True}

    mock_cache.ping.return_value = False
    unavailable = client.get("/api/v1/ready")
    assert unavailable.status_code == 503
    assert unavailable.json() == {"status": "unavailable", "redis": False}


def test_danfse_generate_and_download_flow() -> None:
    app = create_app()
    fake_pdf = b"%PDF-1.7-teste"

    mock_rfb = AsyncMock()
    mock_rfb.gerar_danfse_pdf.return_value = fake_pdf

    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    mock_cache.get_danfse_pdf.return_value = fake_pdf

    app.dependency_overrides[get_rfb_client] = lambda: mock_rfb
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    client = TestClient(app)
    gen_resp = client.post(
        "/api/v1/danfse", json={"xml_nfse": "<NFSe><infNFSe/></NFSe>"}
    )
    assert gen_resp.status_code == 200
    token = gen_resp.json()["download_token"]

    dl_resp = client.get(f"/api/v1/danfse/{token}")
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"] == "application/pdf"
    assert dl_resp.headers["cache-control"] == "no-store"
    assert dl_resp.content == fake_pdf


def test_danfse_returns_404_for_missing_pdf_and_validates_token() -> None:
    app = create_app()
    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    mock_cache.get_danfse_pdf.return_value = None
    app.dependency_overrides[get_cache_service] = lambda: mock_cache
    client = TestClient(app)

    missing = client.get(f"/api/v1/danfse/{'a' * 32}")
    malformed = client.get("/api/v1/danfse/not-a-token")

    assert missing.status_code == 404
    assert malformed.status_code == 422


def test_chat_request_validation_rejects_empty_message() -> None:
    app = create_app()
    app.dependency_overrides[get_agent] = lambda: AsyncMock()
    mock_cache = AsyncMock()
    mock_cache.check_rate_limit.return_value = True
    app.dependency_overrides[get_cache_service] = lambda: mock_cache

    response = TestClient(app).post("/api/v1/chat", json={"message": "  "})

    assert response.status_code == 422
