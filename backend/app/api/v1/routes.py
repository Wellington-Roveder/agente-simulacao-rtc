import re
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.config import Settings, get_settings
from app.core.errors import RateLimitExceededError
from app.core.security import validate_safe_xml
from app.services.cache_service import CacheService
from app.services.openai_agent import FiscalOrchestratorAgent
from app.services.rfb_client import RFBFiscalClient

router = APIRouter(prefix="/api/v1")


# --- Contratos da API Pública ---


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(..., min_length=1, max_length=1500)
    session_id: UUID | None = None

    @field_validator("session_id", mode="before")
    @classmethod
    def require_uuid4(cls, value: Any) -> Any:
        if value is None or isinstance(value, UUID):
            if isinstance(value, UUID) and value.version != 4:
                raise ValueError("session_id deve ser um UUIDv4.")
            return value

        if not isinstance(value, str):
            return value
        compact_uuid4 = re.fullmatch(
            r"[0-9a-fA-F]{12}4[0-9a-fA-F]{3}[89aAbB][0-9a-fA-F]{15}", value
        )
        canonical_uuid4 = re.fullmatch(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-"
            r"[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}",
            value,
        )
        if not (compact_uuid4 or canonical_uuid4):
            raise ValueError("session_id deve estar no formato UUIDv4.")
        return value


class ToolExecutionSummary(BaseModel):
    tool: str
    status: str


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    in_scope: bool
    pii_redacted_count: int
    tools_used: list[ToolExecutionSummary] = Field(default_factory=list)
    fiscal_candidates: list[dict[str, Any]] = Field(default_factory=list)
    calculation_result: dict[str, Any] | None = None


class DanfseGenerateRequest(BaseModel):
    xml_nfse: str = Field(..., min_length=10, max_length=500_000)
    canhoto: bool = True


class DanfseGenerateResponse(BaseModel):
    download_token: str
    download_url: str
    expires_in_seconds: int


# --- Dependências ---


def get_agent(request: Request) -> FiscalOrchestratorAgent:
    return request.app.state.agent


def get_rfb_client(request: Request) -> RFBFiscalClient:
    return request.app.state.rfb_client


def get_cache_service(request: Request) -> CacheService:
    return request.app.state.cache_service


def _successful_calculation_result(
    tool_executions: list[dict[str, Any]],
) -> dict[str, Any] | None:
    calculation_tools = {"simular_regime_regular", "simular_simples_nacional"}
    for execution in reversed(tool_executions):
        tool = execution.get("tool")
        output = execution.get("output")
        if tool not in calculation_tools or not isinstance(output, dict):
            continue
        objects = output.get("objetos")
        if (
            "erro_execucao" in output
            or not isinstance(objects, list)
            or not objects
            or any(
                not isinstance(item, dict)
                or item.get("estadoItem") == "INCONSISTENCIA_ENTRADA"
                for item in objects
            )
        ):
            continue
        return {"tool": tool, "data": output}
    return None


async def enforce_rate_limit(
    request: Request,
    cache: Annotated[CacheService, Depends(get_cache_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    client_ip = request.client.host if request.client else "unknown"
    allowed = await cache.check_rate_limit(
        identifier=client_ip,
        max_requests=settings.rate_limit_requests,
        window_seconds=settings.rate_limit_window_seconds,
    )
    if not allowed:
        raise RateLimitExceededError("Rate limit excedido para o IP.")


# --- Endpoints ---


@router.get("/health", tags=["Infra"])
async def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready", tags=["Infra"])
async def readiness_check(
    cache: Annotated[CacheService, Depends(get_cache_service)],
) -> Response:
    redis_ok = await cache.ping()
    if not redis_ok:
        return Response(
            content='{"status":"unavailable","redis":false}',
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            media_type="application/json",
        )
    return Response(
        content='{"status":"ready","redis":true}',
        status_code=status.HTTP_200_OK,
        media_type="application/json",
    )


@router.post(
    "/chat",
    response_model=ChatResponse,
    tags=["Simulação RTC"],
    dependencies=[Depends(enforce_rate_limit)],
)
async def chat_endpoint(
    body: ChatRequest,
    agent: Annotated[FiscalOrchestratorAgent, Depends(get_agent)],
    cache: Annotated[CacheService, Depends(get_cache_service)],
) -> ChatResponse:
    # Só reaproveita session_id se já existir no Redis; evita fixação de sessão
    session_id = uuid4().hex
    if body.session_id is not None:
        candidate = body.session_id.hex
        if await cache.get_session(candidate) is not None:
            session_id = candidate

    result = await agent.process_message(
        session_id=session_id,
        user_message=body.message,
    )
    summaries = [
        ToolExecutionSummary(
            tool=item["tool"],
            status="error"
            if "erro" in item.get("output", {})
            or "erro_execucao" in item.get("output", {})
            else "ok",
        )
        for item in result.tool_executions
    ]
    return ChatResponse(
        reply=result.reply,
        session_id=result.session_id,
        in_scope=result.in_scope,
        pii_redacted_count=result.pii_redacted_count,
        tools_used=summaries,
        fiscal_candidates=result.fiscal_candidates,
        calculation_result=_successful_calculation_result(result.tool_executions),
    )


@router.post(
    "/danfse",
    response_model=DanfseGenerateResponse,
    tags=["DANFSe"],
    dependencies=[Depends(enforce_rate_limit)],
)
async def gerar_danfse_endpoint(
    request: Request,
    body: DanfseGenerateRequest,
    rfb_client: Annotated[RFBFiscalClient, Depends(get_rfb_client)],
    cache: Annotated[CacheService, Depends(get_cache_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> DanfseGenerateResponse:
    try:
        safe_xml = validate_safe_xml(body.xml_nfse)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    pdf_bytes = await rfb_client.gerar_danfse_pdf(
        xml_nfse=safe_xml,
        canhoto=body.canhoto,
    )
    token = uuid4().hex
    ttl = settings.danfse_ttl_seconds
    await cache.save_danfse_pdf(token=token, pdf_bytes=pdf_bytes, ttl_seconds=ttl)

    download_url = request.app.url_path_for("baixar_danfse_endpoint", token=token)
    return DanfseGenerateResponse(
        download_token=token,
        download_url=download_url,
        expires_in_seconds=ttl,
    )


@router.get("/danfse/{token}", tags=["DANFSe"])
async def baixar_danfse_endpoint(
    token: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")],
    cache: Annotated[CacheService, Depends(get_cache_service)],
) -> Response:
    pdf_bytes = await cache.get_danfse_pdf(token)
    if pdf_bytes is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PDF não encontrado ou expirado.",
        )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="danfse-{token[:8]}.pdf"',
            "Cache-Control": "no-store",
        },
    )
