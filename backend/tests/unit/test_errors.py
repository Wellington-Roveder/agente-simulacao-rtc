import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.errors import (
    CacheServiceError,
    LLMProviderError,
    RateLimitExceededError,
    RFBUnavailableError,
    RFBValidationError,
    register_error_handlers,
)


@pytest.mark.parametrize(
    ("exception_type", "status_code", "public_detail"),
    [
        (
            RateLimitExceededError,
            429,
            "Limite de requisições excedido. Tente novamente em instantes.",
        ),
        (
            RFBValidationError,
            422,
            "Não foi possível processar os dados fiscais ou XML enviados.",
        ),
        (
            RFBUnavailableError,
            503,
            "Motor de cálculo da Receita Federal temporariamente indisponível.",
        ),
        (
            LLMProviderError,
            502,
            "Serviço de interpretação temporariamente indisponível.",
        ),
        (
            CacheServiceError,
            503,
            "Serviço de sessão temporariamente indisponível.",
        ),
    ],
)
def test_domain_errors_return_safe_public_responses(
    exception_type: type[Exception],
    status_code: int,
    public_detail: str,
) -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/failure")
    async def fail() -> None:
        raise exception_type("private diagnostic detail")

    response = TestClient(app).get("/failure")

    assert response.status_code == status_code
    assert response.json() == {"detail": public_detail}
    assert "private diagnostic detail" not in response.text
