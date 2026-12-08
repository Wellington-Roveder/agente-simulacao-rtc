from unittest.mock import AsyncMock

import numpy as np
import pytest

from app.core.config import Settings
from app.services.fiscal_catalog import (
    FiscalCatalogService,
    RegimeBusca,
    TipoItemBusca,
)
from app.services.semantic_router import SemanticMatch, SemanticRouter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("getter", "rfb_method", "cache_key", "raw", "expected"),
    [
        (
            "_get_or_fetch_nbs",
            "listar_nbs",
            "catalogo:nbs:2027-01-01",
            [
                {"codigo": 122011200, "descricao": "  Educação online  "},
                {"codigo": "", "descricao": "Inválido"},
            ],
            [
                {
                    "code": "122011200",
                    "description": "Educação online",
                    "code_type": "NBS",
                }
            ],
        ),
        (
            "_get_or_fetch_ncm",
            "listar_ncm",
            "catalogo:ncm:2027-01-01",
            [
                {"ncm": 2013000, "descricao": " - Carne bovina "},
                {"ncm": "", "descricao": "Inválido"},
            ],
            [
                {
                    "code": "2013000",
                    "description": "Carne bovina",
                    "code_type": "NCM",
                }
            ],
        ),
        (
            "_get_or_fetch_cclasstrib",
            "listar_situacoes_tributarias",
            "catalogo:cclasstrib:2027-01-01",
            [
                {
                    "codigo": "200",
                    "descricao": "  Alíquota reduzida ",
                    "classificacoesTributarias": [
                        {"codigo": "200028", "descricao": "  Educação "},
                        {"codigo": "", "descricao": "Inválido"},
                    ],
                }
            ],
            [
                {
                    "code": "200028",
                    "description": "Educação (Alíquota reduzida)",
                    "code_type": "cClassTrib",
                    "cst": "200",
                    "cst_descricao": "Alíquota reduzida",
                }
            ],
        ),
        (
            "_get_or_fetch_atividades_sn",
            "listar_atividades_simples",
            "catalogo:atividades_sn:2027-01-01",
            [
                {
                    "codigo": "01",
                    "descricao": "  Ensino ",
                    "rotuloAnexo": "Anexo III",
                    "disponivel": True,
                },
                {
                    "codigo": "02",
                    "descricao": "Inativa",
                    "disponivel": False,
                },
            ],
            [
                {
                    "code": "01",
                    "description": "Ensino",
                    "code_type": "cAtivSN",
                    "anexo": "Anexo III",
                }
            ],
        ),
    ],
)
async def test_catalog_normalizes_caches_and_reuses_redis(
    getter: str,
    rfb_method: str,
    cache_key: str,
    raw: list[dict],
    expected: list[dict[str, str]],
) -> None:
    cache = AsyncMock()
    cache.get_fiscal_table.side_effect = [None, expected]
    rfb = AsyncMock()
    getattr(rfb, rfb_method).return_value = raw
    service = FiscalCatalogService(rfb, cache, AsyncMock())

    fetch = getattr(service, getter)
    first = await fetch("2027-01-01")
    second = await fetch("2027-01-01")

    assert first == expected
    assert second == expected
    getattr(rfb, rfb_method).assert_awaited_once_with("2027-01-01")
    cache.set_fiscal_table.assert_awaited_once_with(
        cache_key, expected, ttl_seconds=86400
    )


class _CatalogEmbedder:
    def embed(self, documents: list[str]) -> list[np.ndarray]:
        return [np.array([1.0, float(index + 1)]) for index, _ in enumerate(documents)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regime", "tipo_item", "expected_group", "expected_item_type"),
    [
        ("REGIME_REGULAR", "SERVICO", "candidatos_item", "NBS"),
        ("REGIME_REGULAR", "MERCADORIA", "candidatos_item", "NCM"),
        ("SIMPLES_NACIONAL", None, "candidatos_atividade_sn", "cAtivSN"),
    ],
)
async def test_catalog_search_returns_top_three_candidates(
    regime: RegimeBusca,
    tipo_item: TipoItemBusca | None,
    expected_group: str,
    expected_item_type: str,
) -> None:
    cache = AsyncMock()
    cache.get_fiscal_table.return_value = None
    rfb = AsyncMock()
    rfb.listar_situacoes_tributarias.return_value = [
        {
            "codigo": "200",
            "descricao": "Redução",
            "classificacoesTributarias": [
                {"codigo": f"2000{number:02}", "descricao": f"Classe {number}"}
                for number in range(1, 5)
            ],
        }
    ]
    rfb.listar_nbs.return_value = [
        {"codigo": f"12201120{number}", "descricao": f"Serviço {number}"}
        for number in range(4)
    ]
    rfb.listar_ncm.return_value = [
        {"ncm": f"0201300{number}", "descricao": f"Mercadoria {number}"}
        for number in range(4)
    ]
    rfb.listar_atividades_simples.return_value = [
        {"codigo": f"{number:02}", "descricao": f"Atividade {number}"}
        for number in range(4)
    ]
    service = FiscalCatalogService(
        rfb,
        cache,
        SemanticRouter(settings=Settings(), embedder=_CatalogEmbedder()),
    )

    result = await service.buscar_enquadramento(
        descricao_operacao="operação de teste",
        regime=regime,
        tipo_item=tipo_item,
    )

    assert len(result[expected_group]) == 3
    assert all(
        item["code_type"] == expected_item_type for item in result[expected_group]
    )
    assert len(result["candidatos_cclasstrib"]) == 3
    if regime == "REGIME_REGULAR":
        baseline = result["candidatos_cclasstrib"][0]
        assert baseline["codigo"] == "000001"
        assert baseline["cst"] == "000"
        assert all(
            (item["codigo"], item["cst"]) != ("000001", "000")
            for item in result["candidatos_cclasstrib"][1:]
        )


@pytest.mark.asyncio
async def test_regular_cclasstrib_always_starts_with_full_taxation() -> None:
    cache = AsyncMock()
    cache.get_fiscal_table.return_value = None
    rfb = AsyncMock()
    rfb.listar_situacoes_tributarias.return_value = [
        {
            "codigo": "810",
            "descricao": "Prouni",
            "classificacoesTributarias": [
                {"codigo": "810001", "descricao": "Instituição de ensino"},
            ],
        },
        {
            "codigo": "800",
            "descricao": "Zona Franca",
            "classificacoesTributarias": [
                {"codigo": "800001", "descricao": "Operação incentivada"},
            ],
        },
        {
            "codigo": "000",
            "descricao": "Tributação integral",
            "classificacoesTributarias": [
                {"codigo": "000001", "descricao": "Tributação integral"},
            ],
        },
    ]
    rfb.listar_nbs.return_value = [
        {"codigo": "122044000", "descricao": "Serviço de consultoria"}
    ]
    service = FiscalCatalogService(
        rfb,
        cache,
        SemanticRouter(settings=Settings(), embedder=_CatalogEmbedder()),
    )

    result = await service.buscar_enquadramento(
        "consultoria empresarial", regime="REGIME_REGULAR"
    )

    candidates = result["candidatos_cclasstrib"]
    assert candidates[0]["codigo"] == "000001"
    assert candidates[0]["cst"] == "000"
    assert len(candidates) == 3
    assert len({(item["cst"], item["codigo"]) for item in candidates}) == 3


@pytest.mark.asyncio
async def test_export_activity_is_penalized_without_export_terms() -> None:
    class FixedRouter(SemanticRouter):
        def rank_catalog(
            self,
            query: str,
            catalog: list[dict[str, str]],
            top_k: int = 3,
            cache_key: str | None = None,
        ) -> list[SemanticMatch]:
            if cache_key and cache_key.startswith("atividades_sn:"):
                return [
                    SemanticMatch("03", "Exportação", 0.9, {"code_type": "cAtivSN"}),
                    SemanticMatch(
                        "01", "Mercado interno", 0.8, {"code_type": "cAtivSN"}
                    ),
                    SemanticMatch(
                        "02", "Atividade geral", 0.7, {"code_type": "cAtivSN"}
                    ),
                ][:top_k]
            return []

    cache = AsyncMock()
    cache.get_fiscal_table.return_value = None
    rfb = AsyncMock()
    rfb.listar_situacoes_tributarias.return_value = []
    rfb.listar_atividades_simples.return_value = [
        {"codigo": "03", "descricao": "Exportação"},
        {"codigo": "01", "descricao": "Mercado interno"},
        {"codigo": "02", "descricao": "Atividade geral"},
    ]
    service = FiscalCatalogService(rfb, cache, FixedRouter(settings=Settings()))

    domestic = await service.buscar_enquadramento(
        "venda no mercado interno", regime="SIMPLES_NACIONAL"
    )
    export = await service.buscar_enquadramento(
        "exportação para o exterior", regime="SIMPLES_NACIONAL"
    )

    domestic_candidates = domestic["candidatos_atividade_sn"]
    assert domestic_candidates[0]["codigo"] == "01"
    assert domestic_candidates[2]["codigo"] == "03"
    assert domestic_candidates[2]["similaridade"] == 0.6
    assert export["candidatos_atividade_sn"][0]["codigo"] == "03"


@pytest.mark.asyncio
async def test_explicit_regular_codes_are_returned_from_exact_catalog_lookup() -> None:
    cache = AsyncMock()
    cache.get_fiscal_table.return_value = None
    rfb = AsyncMock()
    rfb.listar_situacoes_tributarias.return_value = [
        {
            "codigo": "000",
            "descricao": "Tributação integral",
            "classificacoesTributarias": [
                {"codigo": "000001", "descricao": "Tributação integral"},
            ],
        },
        {
            "codigo": "200",
            "descricao": "Alíquota reduzida",
            "classificacoesTributarias": [
                {"codigo": "200028", "descricao": "Educação"},
            ],
        },
    ]
    rfb.listar_nbs.return_value = [
        {"codigo": "122011200", "descricao": "Descrição oficial NBS"},
        {"codigo": "122011201", "descricao": "Outro serviço"},
    ]
    rfb.listar_ncm.return_value = [
        {"ncm": "02013000", "descricao": "Descrição oficial NCM"},
        {"ncm": "02013001", "descricao": "Outra mercadoria"},
    ]
    service = FiscalCatalogService(
        rfb,
        cache,
        SemanticRouter(settings=Settings(), embedder=_CatalogEmbedder()),
    )

    result = await service.buscar_enquadramento(
        "NBS 122011200, NCM 02013000, CST 000, cClassTrib 000001",
        regime="REGIME_REGULAR",
        tipo_item="SERVICO",
    )

    assert [
        (candidate["codigo"], candidate["code_type"])
        for candidate in result["candidatos_item"][:2]
    ] == [("122011200", "NBS"), ("02013000", "NCM")]
    assert result["candidatos_item"][0]["descricao"] == "Descrição oficial NBS"
    assert result["candidatos_item"][1]["descricao"] == "Descrição oficial NCM"
    assert result["candidatos_cclasstrib"][0]["codigo"] == "000001"
    assert result["candidatos_cclasstrib"][0]["cst"] == "000"


@pytest.mark.asyncio
async def test_explicit_simple_activity_code_is_returned_from_exact_lookup() -> None:
    cache = AsyncMock()
    cache.get_fiscal_table.return_value = None
    rfb = AsyncMock()
    rfb.listar_situacoes_tributarias.return_value = [
        {
            "codigo": "200",
            "descricao": "Alíquota reduzida",
            "classificacoesTributarias": [
                {"codigo": "200028", "descricao": "Educação"},
                {"codigo": "200029", "descricao": "Outra classificação"},
            ],
        }
    ]
    rfb.listar_atividades_simples.return_value = [
        {"codigo": "01", "descricao": "Ensino"},
        {"codigo": "02", "descricao": "Outra atividade"},
    ]
    service = FiscalCatalogService(
        rfb,
        cache,
        SemanticRouter(settings=Settings(), embedder=_CatalogEmbedder()),
    )

    result = await service.buscar_enquadramento(
        "cAtivSN 01 cClassTrib 200028",
        regime="SIMPLES_NACIONAL",
    )

    assert result["candidatos_atividade_sn"][0]["codigo"] == "01"
    assert result["candidatos_atividade_sn"][0]["descricao"] == "Ensino"
    assert result["candidatos_cclasstrib"][0]["codigo"] == "200028"
