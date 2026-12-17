import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai import APIError

from app.core.config import Settings
from app.core.errors import LLMProviderError, RFBUnavailableError, RFBValidationError
from app.schemas.fiscal import (
    EstadoItemCalculo,
    ObjetoCalculadoRFB,
    OperacaoRegimeGeralInput,
    ResultadoObservabilidadeRFB,
)
from app.services.openai_agent import (
    _LEGAL_DISCLAIMER,
    _TOOLS,
    FiscalOrchestratorAgent,
    _number_appears_in_user_messages,
    _user_confirmed_tool_codes,
)


def test_simples_effective_rates_are_required_in_json_schema() -> None:
    tool_schema = next(
        tool["function"]["parameters"]
        for tool in _TOOLS
        if tool["function"]["name"] == "simular_simples_nacional"
    )
    required = tool_schema["$defs"]["ItemSimplesInput"]["required"]

    assert {"pIBSSN", "pCBSSN"} <= set(required)


def _make_text_completion(content: str) -> SimpleNamespace:
    msg = SimpleNamespace(content=content, tool_calls=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def _make_tool_completion(call_id: str, fn_name: str, args: dict) -> SimpleNamespace:
    fn = SimpleNamespace(name=fn_name, arguments=json.dumps(args))
    tool_call = SimpleNamespace(id=call_id, function=fn)
    msg = SimpleNamespace(
        content=None,
        tool_calls=[tool_call],
        model_dump=lambda **_: {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": fn_name, "arguments": json.dumps(args)},
                }
            ],
        },
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


@pytest.mark.asyncio
async def test_agent_blocks_offtopic_without_calling_llm() -> None:
    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock()

    mock_cache = AsyncMock()
    mock_cache.get_session.return_value = None

    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.9)
    mock_router.is_in_scope.return_value = (False, 0.12)

    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=AsyncMock(),
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
    )

    res = await agent.process_message("sess-1", "Qual a capital da França?")

    assert res.in_scope is False
    mock_llm.chat.completions.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_redacts_pii_and_executes_rfb_tool() -> None:
    tool_args = {
        "dhFatoGerador": "2027-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "numero": 1,
                "nbs": "122011200",
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 1000.0,
                "aliquotasNominais": {
                    "cbs": 8.2,
                    "ibsEstadual": 0.15,
                    "ibsMunicipal": 0.25,
                },
            }
        ],
    }

    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock(
        side_effect=[
            _make_tool_completion("call_1", "simular_regime_regular", tool_args),
            _make_text_completion(
                "Simulação concluída: CBS de R$ 35,20 e IBS de R$ 0,40."
            ),
        ]
    )

    mock_rfb = AsyncMock()
    mock_rfb.calcular_regime_regular.return_value = ResultadoObservabilidadeRFB(
        objetos=[
            ObjetoCalculadoRFB(
                nObj=1,
                estadoItem=EstadoItemCalculo.CALCULO_SIMULADO,
                tribCalc={"IBSCBS": {"gIBSCBS": {"vCBS": "35.20", "vIBS": "0.40"}}},
            )
        ]
    )

    mock_cache = AsyncMock()
    confirmation = (
        "Confirmo o enquadramento no Regime Regular: NBS 122011200, CST 200 e "
        "cClassTrib 200028. Pode simular."
    )
    mock_cache.get_session.return_value = {
        "messages": [],
        "fiscal_candidates": [{"confirmation_prompt": confirmation}],
    }

    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.89)

    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=mock_rfb,
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
    )

    res = await agent.process_message(
        "sess-2",
        f"{confirmation} curso de R$ 1000 "
        "em SP para o CPF 123.456.789-00. CBS 8,2%, IBS estadual 0,15% "
        "e IBS municipal 0,25%.",
    )

    assert res.in_scope is True
    assert res.pii_redacted_count == 1
    assert len(res.tool_executions) == 1
    assert res.tool_executions[0]["tool"] == "simular_regime_regular"

    # Garante que o CPF nunca chegou na chamada ao LLM
    first_call_messages = mock_llm.chat.completions.create.call_args_list[0].kwargs[
        "messages"
    ]
    assert "123.456.789-00" not in json.dumps(first_call_messages)
    assert "[CPF_OCULTO]" in json.dumps(first_call_messages)
    assert (
        mock_llm.chat.completions.create.call_args_list[0].kwargs["max_tokens"] == 1024
    )
    mock_cache.save_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_limits_history_sent_to_llm() -> None:
    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock(
        return_value=_make_text_completion("Resposta")
    )
    mock_cache = AsyncMock()
    mock_cache.get_session.return_value = {
        "messages": [
            {"role": "user", "content": "antiga"},
            {"role": "assistant", "content": "resposta antiga"},
            {"role": "user", "content": "recente"},
        ]
    }
    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.9)

    agent = FiscalOrchestratorAgent(
        settings=Settings(max_history_messages=2),
        rfb_client=AsyncMock(),
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
    )

    await agent.process_message("sess-3", "nova mensagem")

    messages = mock_llm.chat.completions.create.call_args.kwargs["messages"]
    assert [message.get("content") for message in messages[1:]] == [
        "<user_input>recente</user_input>",
        "<user_input>nova mensagem</user_input>",
    ]


@pytest.mark.asyncio
async def test_agent_stops_after_rfb_unavailable() -> None:
    tool_args = {
        "dhFatoGerador": "2027-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "numero": 1,
                "nbs": "122011200",
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 1000.0,
                "aliquotasNominais": {
                    "cbs": 8.2,
                    "ibsEstadual": 0.15,
                    "ibsMunicipal": 0.25,
                },
            }
        ],
    }
    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock(
        return_value=_make_tool_completion(
            "call_1", "simular_regime_regular", tool_args
        )
    )
    mock_rfb = AsyncMock()
    mock_rfb.calcular_regime_regular.side_effect = RFBUnavailableError("sensitive")
    mock_cache = AsyncMock()
    confirmation = (
        "Confirmo o enquadramento no Regime Regular: NBS 122011200, CST 200 e "
        "cClassTrib 200028. Pode simular. CBS 8,2%, IBS estadual 0,15% e "
        "IBS municipal 0,25%."
    )
    mock_cache.get_session.return_value = {
        "messages": [],
        "fiscal_candidates": [{"confirmation_prompt": confirmation}],
    }
    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.9)

    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=mock_rfb,
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
    )

    result = await agent.process_message(
        "sess-4", confirmation
    )

    assert result.reply == (
        "O motor da Receita Federal está temporariamente indisponível. "
        "Tente novamente mais tarde."
    )
    mock_llm.chat.completions.create.assert_awaited_once()


def _make_regular_agent(
    tool_args: dict, rfb: AsyncMock
) -> tuple[FiscalOrchestratorAgent, MagicMock]:
    llm = MagicMock()
    llm.chat.completions.create = AsyncMock(
        side_effect=[
            _make_tool_completion("call-rates", "simular_regime_regular", tool_args),
            _make_text_completion("Simulação concluída."),
        ]
    )
    cache = AsyncMock()
    cache.get_session.return_value = None
    router = MagicMock()
    router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=rfb,
        cache_service=cache,
        semantic_router=router,
        openai_client=llm,
    )
    return agent, llm


def _regular_args_for_year(year: int, with_rates: bool) -> dict:
    item = {
        "numero": 1,
        "nbs": "122011200",
        "cst": "200",
        "cClassTrib": "200028",
        "baseCalculo": 1000.0,
    }
    if with_rates:
        item["aliquotasNominais"] = {
            "cbs": 8.8,
            "ibsEstadual": 0.1,
            "ibsMunicipal": 0.1,
        }
    return {
        "dhFatoGerador": f"{year}-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [item],
    }


def _regular_codes_confirmation() -> str:
    return (
        "Confirmo o enquadramento: NBS 122011200, CST 200 e "
        "cClassTrib 200028."
    )


@pytest.mark.asyncio
async def test_agent_blocks_2027_rates_not_provided_by_user() -> None:
    rfb = AsyncMock()
    agent, _ = _make_regular_agent(_regular_args_for_year(2027, True), rfb)

    result = await agent.process_message(
        "rates-blocked", _regular_codes_confirmation()
    )

    assert result.tool_executions[0]["output"] == {
        "erro_execucao": (
            "Não é permitido preencher alíquotas nominais por conta própria para "
            "2027+. Pergunte ao usuário quais percentuais de CBS, IBS Estadual e "
            "IBS Municipal deseja simular."
        )
    }
    rfb.calcular_regime_regular.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_allows_2026_without_nominal_rates() -> None:
    rfb = AsyncMock()
    rfb.calcular_regime_regular.return_value = ResultadoObservabilidadeRFB(
        objetos=[
            ObjetoCalculadoRFB(nObj=1, estadoItem=EstadoItemCalculo.CALCULADO)
        ]
    )
    args = _regular_args_for_year(2026, False)
    agent, _ = _make_regular_agent(args, rfb)

    result = await agent.process_message(
        "rates-2026", _regular_codes_confirmation()
    )

    assert (
        result.tool_executions[0]["output"]["objetos"][0]["estadoItem"]
        == "CALCULADO"
    )
    rfb.calcular_regime_regular.assert_awaited_once()
    payload = rfb.calcular_regime_regular.await_args.args[0]
    assert all(
        "aliquotasNominais" not in item
        for item in payload.model_dump(exclude_none=True)["itens"]
    )


@pytest.mark.asyncio
async def test_agent_allows_2027_rates_user_provided_with_comma_decimal() -> None:
    rfb = AsyncMock()
    rfb.calcular_regime_regular.return_value = ResultadoObservabilidadeRFB(
        objetos=[
            ObjetoCalculadoRFB(nObj=1, estadoItem=EstadoItemCalculo.CALCULO_SIMULADO)
        ]
    )
    args = _regular_args_for_year(2027, True)
    agent, _ = _make_regular_agent(args, rfb)

    result = await agent.process_message(
        "rates-2027",
        f"{_regular_codes_confirmation()} CBS 8,8%, IBS estadual 0,1% "
        "e IBS municipal 0,1%.",
    )

    assert result.tool_executions[0]["output"]["objetos"][0]["estadoItem"] == (
        "CALCULO_SIMULADO"
    )
    rfb.calcular_regime_regular.assert_awaited_once()


def test_regular_schema_normalizes_nominal_rates_by_year() -> None:
    base = {
        "dhFatoGerador": "2026-06-15T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 15000,
                "aliquotasNominais": {
                    "cbs": 8.8,
                    "ibsEstadual": 0.05,
                    "ibsMunicipal": 0.05,
                },
            }
        ],
    }
    payload_2026 = OperacaoRegimeGeralInput.model_validate(base)

    assert "aliquotasNominais" not in payload_2026.model_dump(
        exclude_none=True
    )["itens"][0]

    base["dhFatoGerador"] = "2027-06-15T10:00:00-03:00"
    del base["itens"][0]["aliquotasNominais"]
    with pytest.raises(
        ValueError,
        match="Para fatos geradores a partir de 01/01/2027",
    ):
        OperacaoRegimeGeralInput.model_validate(base)


@pytest.mark.asyncio
async def test_agent_blocks_codes_not_supplied_by_user() -> None:
    tool_args = {
        "dhFatoGerador": "2027-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "numero": 1,
                "nbs": "122011200",
                "cst": "200",
                "cClassTrib": "200028",
                "baseCalculo": 1000.0,
            }
        ],
    }
    llm = MagicMock()
    llm.chat.completions.create = AsyncMock(
        side_effect=[
            _make_tool_completion(
                "call-1", "simular_regime_regular", tool_args
            ),
            _make_text_completion("Vou buscar as opções de enquadramento."),
        ]
    )
    rfb = AsyncMock()
    cache = AsyncMock()
    cache.get_session.return_value = {"messages": [], "fiscal_candidates": []}
    router = MagicMock()
    router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=rfb,
        cache_service=cache,
        semantic_router=router,
        openai_client=llm,
    )

    result = await agent.process_message("sess-no-confirm", "Simule esta operação.")

    assert result.tool_executions[0]["output"] == {
        "erro_execucao": (
            "Não é permitido simular sem confirmação explícita do usuário. "
            "Chame buscar_enquadramento_fiscal primeiro para apresentar as "
            "opções ao usuário."
        )
    }
    rfb.calcular_regime_regular.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_message", "confirmed"),
    [
        ("Simule 1 serviço de R$ 500,00", False),
        ("CST 000 e cClassTrib 000001", True),
    ],
)
async def test_agent_requires_exact_confirmation_for_short_codes(
    user_message: str, confirmed: bool
) -> None:
    tool_args = {
        "dhFatoGerador": "2026-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "numero": 1,
                "cst": "000",
                "cClassTrib": "000001",
                "baseCalculo": 500.0,
            }
        ],
    }
    llm = MagicMock()
    llm.chat.completions.create = AsyncMock(
        side_effect=[
            _make_tool_completion("calc", "simular_regime_regular", tool_args),
            _make_text_completion("Simulação concluída."),
        ]
    )
    rfb = AsyncMock()
    rfb.calcular_regime_regular.return_value = SimpleNamespace(
        model_dump=lambda **_: {"resultado": "simulado"}
    )
    cache = AsyncMock()
    cache.get_session.return_value = {"messages": []}
    router = MagicMock()
    router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=rfb,
        cache_service=cache,
        semantic_router=router,
        openai_client=llm,
    )

    result = await agent.process_message("short-codes", user_message)

    if confirmed:
        rfb.calcular_regime_regular.assert_awaited_once()
    else:
        assert result.tool_executions[0]["output"]["erro_execucao"]
        rfb.calcular_regime_regular.assert_not_awaited()


def test_unprefixed_cst_requires_matching_lookup_result() -> None:
    args = {
        "itens": [{"cst": "000", "cClassTrib": "000001"}],
    }
    history = [
        {"role": "user", "content": "<user_input>000 e 000001</user_input>"},
        {
            "role": "tool",
            "content": json.dumps(
                {"candidatos_cclasstrib": [{"codigo": "000001", "cst": "000"}]}
            ),
        },
    ]

    assert _user_confirmed_tool_codes(
        "simular_regime_regular", args, history
    )


def test_number_confirmation_accepts_trailing_punctuation() -> None:
    assert _number_appears_in_user_messages(
        8, ["CBS 8, IBS estadual 0,1. IBS municipal 0,1."]
    )
    assert _number_appears_in_user_messages(0.1, ["IBS estadual 0,1."])


def test_cativsn_requires_its_label_for_confirmation() -> None:
    args = {"itens": [{"cAtivSN": "01", "cClassTrib": "000001"}]}
    history = [
        {"role": "user", "content": "Simples Nacional, 01/03/2027, código 000001."}
    ]

    assert not _user_confirmed_tool_codes(
        "simular_simples_nacional", args, history
    )

    history[0]["content"] = "cAtivSN 01 e cClassTrib 000001."
    assert _user_confirmed_tool_codes(
        "simular_simples_nacional", args, history
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        "Resposta final.",
        f"Resposta final.\n\n{_LEGAL_DISCLAIMER}",
    ],
)
async def test_agent_appends_legal_disclaimer_once(response: str) -> None:
    llm = MagicMock()
    llm.chat.completions.create = AsyncMock(
        return_value=_make_text_completion(response)
    )
    cache = AsyncMock()
    cache.get_session.return_value = {"messages": []}
    router = MagicMock()
    router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=AsyncMock(),
        cache_service=cache,
        semantic_router=router,
        openai_client=llm,
    )

    result = await agent.process_message("disclaimer", "Simule CBS e IBS")

    assert result.reply.endswith(_LEGAL_DISCLAIMER)
    assert result.reply.count(_LEGAL_DISCLAIMER) == 1


@pytest.mark.asyncio
async def test_agent_translates_llm_api_error() -> None:
    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock(
        side_effect=APIError(
            "provider offline",
            request=httpx.Request("POST", "https://llm.test"),
            body=None,
        )
    )
    mock_cache = AsyncMock()
    mock_cache.get_session.return_value = None
    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=AsyncMock(),
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
    )

    with pytest.raises(LLMProviderError, match="Falha na API"):
        await agent.process_message("sess-api-error", "Simule CBS e IBS")


@pytest.mark.asyncio
async def test_execute_tool_validates_simples_and_arguments() -> None:
    mock_rfb = AsyncMock()
    mock_rfb.calcular_simples_nacional.return_value = ResultadoObservabilidadeRFB(
        objetos=[
            ObjetoCalculadoRFB(
                nObj=1,
                estadoItem=EstadoItemCalculo.CALCULADO,
            )
        ]
    )
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=mock_rfb,
        cache_service=AsyncMock(),
        semantic_router=MagicMock(),
        openai_client=MagicMock(),
    )
    arguments = {
        "data": "2027-03-10",
        "itens": [
            {
                "baseCalculo": "100.00",
                "pIBSSN": "0.10",
                "pCBSSN": "0.90",
            }
        ],
    }

    result = await agent._execute_tool(
        "simular_simples_nacional", json.dumps(arguments)
    )

    assert result["objetos"][0]["estadoItem"] == "CALCULADO"
    mock_rfb.calcular_simples_nacional.assert_awaited_once()

    invalid_json = await agent._execute_tool("qualquer", "{")
    invalid_payload = await agent._execute_tool(
        "simular_simples_nacional",
        json.dumps({"data": "2027-03-10", "itens": []}),
    )
    unknown_tool = await agent._execute_tool("nao_existe", "{}")

    assert "Argumentos JSON inválidos" in invalid_json["erro"]
    assert "erro_execucao" in invalid_payload
    assert "Ferramenta desconhecida" in unknown_tool["erro"]


@pytest.mark.asyncio
async def test_execute_tool_translates_rfb_validation_error() -> None:
    mock_rfb = AsyncMock()
    mock_rfb.calcular_simples_nacional.side_effect = RFBValidationError("entrada")
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=mock_rfb,
        cache_service=AsyncMock(),
        semantic_router=MagicMock(),
        openai_client=MagicMock(),
    )

    result = await agent._execute_tool(
        "simular_simples_nacional",
        json.dumps(
            {
                "data": "2027-03-10",
                "itens": [
                    {
                        "baseCalculo": "100.00",
                        "pIBSSN": "0.10",
                        "pCBSSN": "0.90",
                    }
                ],
            }
        ),
    )

    assert result == {"erro_execucao": "entrada"}


@pytest.mark.asyncio
async def test_consultar_atividades_uses_cache_or_fetches_and_caches() -> None:
    cache = AsyncMock()
    rfb = AsyncMock()
    activities = [{"code": f"{number:02}"} for number in range(25)]
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=rfb,
        cache_service=cache,
        semantic_router=MagicMock(),
        openai_client=MagicMock(),
    )

    cache.get_fiscal_table.return_value = activities
    cached = await agent._execute_tool(
        "consultar_atividades_simples", '{"data_vigencia":"2027-03-10"}'
    )
    assert cached["fonte"] == "cache_redis"
    assert len(cached["atividades"]) == 20
    rfb.listar_atividades_simples.assert_not_awaited()

    cache.get_fiscal_table.return_value = None
    rfb.listar_atividades_simples.return_value = activities
    fetched = await agent._execute_tool(
        "consultar_atividades_simples", '{"data_vigencia":"2027-03-10"}'
    )
    assert fetched["fonte"] == "rfb_api"
    assert len(fetched["atividades"]) == 20
    cache.set_fiscal_table.assert_awaited_once_with(
        "atividades_sn:2027-03-10", activities
    )


@pytest.mark.asyncio
async def test_agent_returns_fallback_when_tool_round_limit_is_reached() -> None:
    mock_llm = MagicMock()
    mock_llm.chat.completions.create = AsyncMock(
        return_value=_make_tool_completion("call", "inexistente", {})
    )
    mock_cache = AsyncMock()
    mock_cache.get_session.return_value = None
    mock_router = MagicMock()
    mock_router.is_in_scope.return_value = (True, 0.9)
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=AsyncMock(),
        cache_service=mock_cache,
        semantic_router=mock_router,
        openai_client=mock_llm,
        max_tool_rounds=2,
    )

    result = await agent.process_message("sess-rounds", "Simule uma operação")

    assert "limite de etapas" in result.reply
    assert len(result.tool_executions) == 2
    assert mock_llm.chat.completions.create.await_count == 2
