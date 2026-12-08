import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import Settings
from app.schemas.fiscal import (
    EstadoItemCalculo,
    ObjetoCalculadoRFB,
    ResultadoObservabilidadeRFB,
)
from app.services.openai_agent import FiscalOrchestratorAgent


def _text_completion(content: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))
        ]
    )


def _tool_completion(call_id: str, name: str, args: dict) -> SimpleNamespace:
    encoded_args = json.dumps(args)
    call = SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=encoded_args),
    )
    message = SimpleNamespace(
        content=None,
        tool_calls=[call],
        model_dump=lambda **_: {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": encoded_args},
                }
            ],
        },
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _SessionCache:
    def __init__(self) -> None:
        self.state: dict | None = None

    async def get_session(self, _: str) -> dict | None:
        return self.state

    async def save_session(self, _: str, state: dict) -> None:
        self.state = state


@pytest.mark.asyncio
async def test_human_in_the_loop_requires_confirmation_before_calculation() -> None:
    candidates = {
        "regime": "REGIME_REGULAR",
        "candidatos_item": [
            {
                "codigo": f"12201120{index}",
                "descricao": f"Serviço de educação {index}",
                "code_type": "NBS",
            }
            for index in range(3)
        ],
        "candidatos_cclasstrib": [
            {
                "codigo": "000001",
                "cst": "000",
                "cst_descricao": "Tributação integral",
                "descricao": "Tributação integral",
            },
            {
                "codigo": "200028",
                "cst": "200",
                "cst_descricao": "Alíquota reduzida",
                "descricao": "Redução de alíquota",
            },
            {
                "codigo": "200029",
                "cst": "200",
                "cst_descricao": "Alíquota reduzida",
                "descricao": "Redução específica",
            },
        ],
    }
    calculation_args = {
        "dhFatoGerador": "2027-03-10T10:00:00-03:00",
        "municipio": 3550308,
        "uf": "SP",
        "itens": [
            {
                "numero": 1,
                "nbs": "122011200",
                "cst": "000",
                "cClassTrib": "000001",
                "baseCalculo": 1000.0,
                "aliquotasNominais": {
                    "cbs": 8.8,
                    "ibsEstadual": 0.1,
                    "ibsMunicipal": 0.1,
                },
            }
        ],
    }
    llm = MagicMock()
    llm.chat.completions.create = AsyncMock(
        side_effect=[
            _tool_completion(
                "lookup-1",
                "buscar_enquadramento_fiscal",
                {
                    "descricao_operacao": "Curso online",
                    "regime": "REGIME_REGULAR",
                    "tipo_item": "SERVICO",
                },
            ),
            _text_completion("| Código | Tipo/CST | Descrição Oficial |\n| NBS ..."),
            _tool_completion("calc-1", "simular_regime_regular", calculation_args),
            _text_completion("CBS e IBS simulados pela Receita Federal."),
        ]
    )
    rfb = AsyncMock()
    rfb.calcular_regime_regular.return_value = ResultadoObservabilidadeRFB(
        objetos=[
            ObjetoCalculadoRFB(
                nObj=1,
                estadoItem=EstadoItemCalculo.CALCULO_SIMULADO,
                tribCalc={"IBSCBS": {"gIBSCBS": {"vCBS": "35.20", "vIBS": "0.40"}}},
            )
        ]
    )
    catalog = AsyncMock()
    catalog.buscar_enquadramento.return_value = candidates
    router = MagicMock()
    router.is_in_scope.side_effect = [(True, 0.9), (False, 0.1)]
    agent = FiscalOrchestratorAgent(
        settings=Settings(),
        rfb_client=rfb,
        cache_service=_SessionCache(),
        semantic_router=router,
        openai_client=llm,
        catalog_service=catalog,
    )

    first_turn = await agent.process_message("rag-session", "Curso online por R$ 1000")

    catalog.buscar_enquadramento.assert_awaited_once_with(
        descricao_operacao="Curso online",
        regime="REGIME_REGULAR",
        tipo_item="SERVICO",
        data_vigencia="2027-01-01",
    )
    assert first_turn.fiscal_candidates == agent._build_ui_candidates(candidates)
    assert len(first_turn.fiscal_candidates) == 4
    assert [entry["tool"] for entry in first_turn.tool_executions] == [
        "buscar_enquadramento_fiscal"
    ]
    rfb.calcular_regime_regular.assert_not_awaited()

    second_turn = await agent.process_message(
        "rag-session",
        first_turn.fiscal_candidates[0]["confirmation_prompt"]
        + " CBS 8,8%, IBS estadual 0,1% e IBS municipal 0,1%.",
    )

    assert "simulados" in second_turn.reply
    assert [entry["tool"] for entry in second_turn.tool_executions] == [
        "simular_regime_regular"
    ]
    assert router.is_in_scope.call_count == 2
    rfb.calcular_regime_regular.assert_awaited_once()


def test_build_ui_candidates_for_regular_and_simples_regimes() -> None:
    regular = FiscalOrchestratorAgent._build_ui_candidates(
        {
            "regime": "REGIME_REGULAR",
            "candidatos_item": [
                {
                    "codigo": "122011200",
                    "descricao": "Educação online",
                    "code_type": "NBS",
                },
                {
                    "codigo": "02013000",
                    "descricao": "Carne bovina",
                    "code_type": "NCM",
                },
            ],
            "candidatos_cclasstrib": [
                {
                    "codigo": "000001",
                    "cst": "000",
                    "cst_descricao": "Tributação integral",
                    "descricao": "Tributação integral",
                },
                {
                    "codigo": "200028",
                    "cst": "200",
                    "cst_descricao": "Alíquota reduzida",
                    "descricao": "Redução de alíquota",
                },
                {
                    "codigo": "200029",
                    "cst": "200",
                    "cst_descricao": "Alíquota reduzida",
                    "descricao": "Redução específica",
                },
            ],
        }
    )
    simples = FiscalOrchestratorAgent._build_ui_candidates(
        {
            "regime": "SIMPLES_NACIONAL",
            "candidatos_atividade_sn": [
                {"codigo": "01", "descricao": "Ensino"},
            ],
            "candidatos_cclasstrib": [{"codigo": "200028"}],
        }
    )

    assert len(regular) == 4
    assert regular[0]["label"] == "NBS 122011200 • CST 000 • cClassTrib 000001"
    assert regular[1]["label"] == "NBS 122011200 • CST 200 • cClassTrib 200028"
    assert regular[2]["label"] == "NBS 122011200 • CST 200 • cClassTrib 200029"
    assert regular[3]["label"] == "NCM 02013000 • CST 000 • cClassTrib 000001"
    assert "Tributação integral" in regular[0]["description"]
    assert "Alíquota reduzida" in regular[1]["description"]
    assert (
        "Confirmo o enquadramento no Regime Regular"
        in regular[0]["confirmation_prompt"]
    )
    assert simples[0]["label"] == "cAtivSN 01 • cClassTrib 200028"
    assert (
        "Confirmo o enquadramento no Simples Nacional"
        in simples[0]["confirmation_prompt"]
    )

    regular_without_items = FiscalOrchestratorAgent._build_ui_candidates(
        {
            "regime": "REGIME_REGULAR",
            "candidatos_item": [],
            "candidatos_cclasstrib": [
                {
                    "codigo": "000001",
                    "cst": "000",
                    "cst_descricao": "Tributação integral",
                    "descricao": "Tributação integral",
                }
            ],
        }
    )
    assert regular_without_items[0]["label"] == "CST 000 • cClassTrib 000001"
    assert "CST 000 e cClassTrib 000001" in regular_without_items[0][
        "confirmation_prompt"
    ]
