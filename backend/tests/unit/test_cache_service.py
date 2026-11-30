from unittest.mock import AsyncMock

import pytest
from redis.exceptions import RedisError

from app.core.config import Settings
from app.services.cache_service import CacheService, CacheServiceError


@pytest.fixture
def mock_redis() -> AsyncMock:
    return AsyncMock()


@pytest.fixture
def cache_service(mock_redis: AsyncMock) -> CacheService:
    settings = Settings(session_ttl_seconds=900)
    return CacheService(settings=settings, redis_client=mock_redis)


@pytest.mark.asyncio
async def test_save_and_get_session(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    state = {"regime": "SIMPLES_NACIONAL", "mensagens": ["Olá"]}
    await cache_service.save_session("sess-123", state)

    mock_redis.set.assert_awaited_once()
    args, kwargs = mock_redis.set.call_args
    assert args[0] == "rtc:session:sess-123"
    assert isinstance(args[1], bytes)
    assert kwargs["ex"] == 900

    mock_redis.get.return_value = args[1]
    recovered = await cache_service.get_session("sess-123")
    assert recovered == state


@pytest.mark.asyncio
async def test_get_session_cache_miss_returns_none(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.get.return_value = None
    assert await cache_service.get_session("inexistente") is None


@pytest.mark.asyncio
async def test_save_and_get_danfse_pdf_bytes(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    fake_pdf = b"%PDF-1.7\nconteudo_binario_danfse"
    await cache_service.save_danfse_pdf("tok-abc", fake_pdf, ttl_seconds=600)

    mock_redis.set.assert_awaited_once_with("rtc:danfse:tok-abc", fake_pdf, ex=600)

    mock_redis.get.return_value = fake_pdf
    recovered = await cache_service.get_danfse_pdf("tok-abc")
    assert recovered == fake_pdf


@pytest.mark.asyncio
async def test_redis_error_raises_cache_service_error(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.get.side_effect = RedisError("Connection refused sess-erro")

    with pytest.raises(
        CacheServiceError, match="Falha ao recuperar sessão"
    ) as exc_info:
        await cache_service.get_session("sess-erro")
    assert "sess-erro" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_danfse_cache_errors_do_not_include_token(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.set.side_effect = RedisError("Connection refused")
    token = "sensitive-download-token"

    with pytest.raises(CacheServiceError) as exc_info:
        await cache_service.save_danfse_pdf(token, b"%PDF")

    assert token not in str(exc_info.value)


@pytest.mark.asyncio
async def test_fiscal_table_round_trip_and_cache_miss(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    data = [{"codigo": "01", "descricao": "Serviço"}]
    mock_redis.get.return_value = None

    assert await cache_service.get_fiscal_table("atividades") is None

    await cache_service.set_fiscal_table("atividades", data, ttl_seconds=120)
    mock_redis.set.assert_awaited_once_with(
        "rtc:fiscal:atividades",
        '[{"codigo": "01", "descricao": "Serviço"}]'.encode(),
        ex=120,
    )
    mock_redis.get.return_value = mock_redis.set.call_args.args[1]
    assert await cache_service.get_fiscal_table("atividades") == data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("redis_method", "operation", "args", "message"),
    [
        ("set", "save_session", ("sess-1", {}), "Falha ao salvar sessão"),
        (
            "get",
            "get_fiscal_table",
            ("atividades",),
            "Falha ao ler tabela fiscal",
        ),
        (
            "set",
            "set_fiscal_table",
            ("atividades", []),
            "Falha ao gravar tabela fiscal",
        ),
        ("delete", "delete_session", ("sess-1",), "Falha ao remover sessão"),
        ("set", "save_danfse_pdf", ("token", b"%PDF"), "Falha ao armazenar PDF"),
        ("get", "get_danfse_pdf", ("token",), "Falha ao recuperar PDF"),
        ("incr", "check_rate_limit", ("127.0.0.1", 2, 60), "Falha ao verificar limite"),
    ],
)
async def test_redis_operation_errors_are_wrapped(
    cache_service: CacheService,
    mock_redis: AsyncMock,
    redis_method: str,
    operation: str,
    args: tuple,
    message: str,
) -> None:
    getattr(mock_redis, redis_method).side_effect = RedisError("redis unavailable")

    with pytest.raises(CacheServiceError, match=message):
        await getattr(cache_service, operation)(*args)


@pytest.mark.asyncio
async def test_invalid_cached_json_is_wrapped(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.get.return_value = b"{invalid"

    with pytest.raises(CacheServiceError, match="Falha ao recuperar sessão"):
        await cache_service.get_session("sess-1")


@pytest.mark.asyncio
async def test_rate_limit_sets_expiry_on_first_request_and_enforces_limit(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.incr.side_effect = [1, 2, 3]

    assert await cache_service.check_rate_limit("ip-1", 2, 60) is True
    assert await cache_service.check_rate_limit("ip-1", 2, 60) is True
    assert await cache_service.check_rate_limit("ip-1", 2, 60) is False

    mock_redis.expire.assert_awaited_once_with("rtc:ratelimit:ip-1", 60)


@pytest.mark.asyncio
async def test_ping_and_close_delegate_to_redis(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.ping.return_value = True

    assert await cache_service.ping() is True
    await cache_service.close()

    mock_redis.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_ping_returns_false_when_redis_is_unavailable(
    cache_service: CacheService, mock_redis: AsyncMock
) -> None:
    mock_redis.ping.side_effect = RedisError("offline")

    assert await cache_service.ping() is False
