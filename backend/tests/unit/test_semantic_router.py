import numpy as np
import pytest

from app.core.config import Settings
from app.services.semantic_router import SemanticRouter


class FakeEmbedder:
    """Embedder determinístico em 3 eixos: [tributos/educação, culinária, software]."""

    def embed(self, documents: list[str]) -> list[np.ndarray]:
        vectors: list[np.ndarray] = []
        for doc in documents:
            lower = doc.lower()
            if any(
                w in lower
                for w in (
                    "imposto",
                    "cbs",
                    "ibs",
                    "tribut",
                    "curso",
                    "educação",
                    "danfse",
                )
            ):
                vectors.append(np.array([1.0, 0.0, 0.0], dtype=np.float32))
            elif any(w in lower for w in ("bolo", "receita culinária", "chocolate")):
                vectors.append(np.array([0.0, 1.0, 0.0], dtype=np.float32))
            else:
                vectors.append(np.array([0.0, 0.0, 1.0], dtype=np.float32))
        return vectors


def test_is_in_scope_accepts_fiscal_query_and_rejects_offtopic() -> None:
    router = SemanticRouter(
        settings=Settings(),
        embedder=FakeEmbedder(),
        scope_threshold=0.5,
    )

    in_scope, score_ok = router.is_in_scope(
        "Quero simular CBS e IBS de um curso online"
    )
    off_topic, score_bad = router.is_in_scope(
        "Me dê uma receita culinária de bolo de chocolate"
    )

    assert in_scope is True
    assert score_ok >= 0.99
    assert off_topic is False
    assert score_bad == 0.0


def test_rank_catalog_returns_best_fiscal_match_first() -> None:
    router = SemanticRouter(settings=Settings(), embedder=FakeEmbedder())
    catalog = [
        {"code": "999999", "description": "Receita culinária artesanal", "cst": "000"},
        {
            "code": "122011200",
            "description": "Serviços de educação e ensino",
            "cst": "200",
        },
    ]

    matches = router.rank_catalog("Simular venda de curso gravado", catalog, top_k=2)

    assert len(matches) == 2
    assert matches[0].code == "122011200"
    assert matches[0].metadata["cst"] == "200"
    assert matches[0].score > matches[1].score


def test_rank_catalog_combines_cosine_and_normalized_lexical_overlap() -> None:
    class HybridEmbedder:
        def embed(self, documents: list[str]) -> list[np.ndarray]:
            vectors = {
                "curso online": np.array([1.0, 0.0], dtype=np.float32),
                "serviço genérico": np.array([1.0, 0.0], dtype=np.float32),
                "curso online avançado": np.array([0.8, 0.6], dtype=np.float32),
            }
            return [vectors[document.casefold()] for document in documents]

    router = SemanticRouter(settings=Settings(), embedder=HybridEmbedder())
    catalog = [
        {"code": "01", "description": "Serviço genérico"},
        {"code": "02", "description": "Curso online avançado"},
    ]

    matches = router.rank_catalog("curso online", catalog, top_k=2)

    assert [match.code for match in matches] == ["02", "01"]
    assert matches[0].score == pytest.approx(0.76)
    assert matches[1].score == pytest.approx(0.7)


def test_rank_catalog_reuses_cached_embeddings_for_same_catalog_size() -> None:
    class CountingEmbedder(FakeEmbedder):
        def __init__(self) -> None:
            self.documents: list[list[str]] = []

        def embed(self, documents: list[str]) -> list[np.ndarray]:
            self.documents.append(documents)
            return super().embed(documents)

    embedder = CountingEmbedder()
    router = SemanticRouter(settings=Settings(), embedder=embedder)
    catalog = [
        {"code": "01", "description": "Serviço de educação"},
        {"code": "02", "description": "Curso de formação"},
    ]

    router.rank_catalog("curso", catalog, cache_key="catalogo:teste")
    router.rank_catalog("educação", catalog, cache_key="catalogo:teste")

    assert embedder.documents == [
        ["Serviço de educação", "Curso de formação"],
        ["curso"],
        ["educação"],
    ]


def test_empty_queries_and_catalog_return_empty_results() -> None:
    router = SemanticRouter(settings=Settings(), embedder=FakeEmbedder())

    assert router.is_in_scope("   ") == (False, 0.0)
    assert router.rank_catalog("consulta fiscal", []) == []
    assert router.rank_catalog(" ", [{"code": "01", "description": "Serviço"}]) == []


def test_embedder_is_initialized_lazily(monkeypatch) -> None:
    instances = []

    class TrackedEmbedder(FakeEmbedder):
        def __init__(self, model_name: str) -> None:
            instances.append(model_name)

    monkeypatch.setattr("app.services.semantic_router.TextEmbedding", TrackedEmbedder)
    router = SemanticRouter(settings=Settings(embedding_model_name="local-test-model"))

    assert instances == []
    assert router.is_in_scope("Simular CBS de um serviço")[0] is True
    assert instances == ["local-test-model"]
