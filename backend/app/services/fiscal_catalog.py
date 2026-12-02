from typing import Any, Literal

from app.services.cache_service import CacheService
from app.services.rfb_client import RFBFiscalClient
from app.services.semantic_router import SemanticMatch, SemanticRouter

RegimeBusca = Literal["REGIME_REGULAR", "SIMPLES_NACIONAL"]
TipoItemBusca = Literal["SERVICO", "MERCADORIA"]


class FiscalCatalogService:
    """
    Ingere, normaliza e cacheia (Redis TTL 24h) os catálogos oficiais da RFB
    e executa busca vetorial local via SemanticRouter.
    """

    def __init__(
        self,
        rfb_client: RFBFiscalClient,
        cache_service: CacheService,
        semantic_router: SemanticRouter,
    ) -> None:
        self._rfb = rfb_client
        self._cache = cache_service
        self._router = semantic_router

    async def _get_or_fetch_nbs(self, data_vigencia: str) -> list[dict[str, str]]:
        key = f"catalogo:nbs:{data_vigencia}"
        cached = await self._cache.get_fiscal_table(key)
        if cached is not None:
            return cached

        raw = await self._rfb.listar_nbs(data_vigencia)
        normalized = [
            {
                "code": str(item["codigo"]),
                "description": str(item["descricao"]).strip(),
                "code_type": "NBS",
            }
            for item in raw
            if item.get("codigo") and item.get("descricao")
        ]
        await self._cache.set_fiscal_table(key, normalized, ttl_seconds=86400)
        return normalized

    async def _get_or_fetch_ncm(self, data_vigencia: str) -> list[dict[str, str]]:
        key = f"catalogo:ncm:{data_vigencia}"
        cached = await self._cache.get_fiscal_table(key)
        if cached is not None:
            return cached

        raw = await self._rfb.listar_ncm(data_vigencia)
        normalized = [
            {
                "code": str(item["ncm"]),
                "description": str(item["descricao"]).lstrip("- ").strip(),
                "code_type": "NCM",
            }
            for item in raw
            if item.get("ncm") and item.get("descricao")
        ]
        await self._cache.set_fiscal_table(key, normalized, ttl_seconds=86400)
        return normalized

    async def _get_or_fetch_cclasstrib(
        self, data_vigencia: str
    ) -> list[dict[str, str]]:
        key = f"catalogo:cclasstrib:{data_vigencia}"
        cached = await self._cache.get_fiscal_table(key)
        if cached is not None:
            return cached

        raw = await self._rfb.listar_situacoes_tributarias(data_vigencia)
        normalized: list[dict[str, str]] = []
        for cst_group in raw:
            cst_code = str(cst_group.get("codigo", ""))
            cst_desc = str(cst_group.get("descricao", "")).strip()
            for ct in cst_group.get("classificacoesTributarias") or []:
                ct_code = str(ct.get("codigo", ""))
                ct_desc = str(ct.get("descricao", "")).strip()
                if ct_code and ct_desc:
                    normalized.append(
                        {
                            "code": ct_code,
                            "description": f"{ct_desc} ({cst_desc})",
                            "code_type": "cClassTrib",
                            "cst": cst_code,
                            "cst_descricao": cst_desc,
                        }
                    )
        await self._cache.set_fiscal_table(key, normalized, ttl_seconds=86400)
        return normalized

    async def _get_or_fetch_atividades_sn(
        self, data_vigencia: str
    ) -> list[dict[str, str]]:
        key = f"catalogo:atividades_sn:{data_vigencia}"
        cached = await self._cache.get_fiscal_table(key)
        if cached is not None:
            return cached

        raw = await self._rfb.listar_atividades_simples(data_vigencia)
        normalized = [
            {
                "code": str(item["codigo"]),
                "description": str(item["descricao"]).strip(),
                "code_type": "cAtivSN",
                "anexo": str(
                    item.get("rotuloAnexo") or item.get("anexoSemFatorR") or ""
                ),
            }
            for item in raw
            if item.get("codigo")
            and item.get("descricao")
            and item.get("disponivel", True)
        ]
        await self._cache.set_fiscal_table(key, normalized, ttl_seconds=86400)
        return normalized

    @staticmethod
    def _serialize_matches(matches: list[SemanticMatch]) -> list[dict[str, Any]]:
        return [
            {
                "codigo": m.code,
                "descricao": m.description,
                "similaridade": round(m.score, 4),
                **m.metadata,
            }
            for m in matches
        ]

    async def buscar_enquadramento(
        self,
        descricao_operacao: str,
        regime: RegimeBusca,
        tipo_item: TipoItemBusca | None = None,
        data_vigencia: str = "2027-01-01",
    ) -> dict[str, Any]:
        cclasstrib_cat = await self._get_or_fetch_cclasstrib(data_vigencia)
        top_cclasstrib = self._router.rank_catalog(
            descricao_operacao,
            cclasstrib_cat,
            top_k=3,
            cache_key=f"cclasstrib:{data_vigencia}",
        )

        if regime == "SIMPLES_NACIONAL":
            sn_cat = await self._get_or_fetch_atividades_sn(data_vigencia)
            top_sn = self._router.rank_catalog(
                descricao_operacao,
                sn_cat,
                top_k=3,
                cache_key=f"atividades_sn:{data_vigencia}",
            )
            return {
                "regime": regime,
                "data_vigencia": data_vigencia,
                "candidatos_atividade_sn": self._serialize_matches(top_sn),
                "candidatos_cclasstrib": self._serialize_matches(top_cclasstrib),
            }

        # Regime Regular: busca NBS (serviço) ou NCM (mercadoria)
        if tipo_item == "MERCADORIA":
            item_cat = await self._get_or_fetch_ncm(data_vigencia)
            cache_id = f"ncm:{data_vigencia}"
        else:
            item_cat = await self._get_or_fetch_nbs(data_vigencia)
            cache_id = f"nbs:{data_vigencia}"

        top_items = self._router.rank_catalog(
            descricao_operacao,
            item_cat,
            top_k=3,
            cache_key=cache_id,
        )

        return {
            "regime": regime,
            "data_vigencia": data_vigencia,
            "candidatos_item": self._serialize_matches(top_items),
            "candidatos_cclasstrib": self._serialize_matches(top_cclasstrib),
        }
