from unittest.mock import AsyncMock

import numpy as np
import pytest

from app.core.config import Settings
from app.services.fiscal_catalog import (
    FiscalCatalogService,
    RegimeBusca,
    TipoItemBusca,
)
from app.services.semantic_router import SemanticRouter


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
