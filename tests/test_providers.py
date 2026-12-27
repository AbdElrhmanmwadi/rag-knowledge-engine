"""Every configurable provider must be constructible through its factory."""
from types import SimpleNamespace

import pytest

from stores.LLMEnum import DocumentTypeEnum
from stores.llm.providers.LLMProviderFactory import LLMProviderFactory
from stores.Vectordb.provider.QdrantDBProvider import QdrantDBProvider
from stores.Vectordb.VectorDBProviderFactory import VectorDBProviderFactory


@pytest.fixture
def config():
    return SimpleNamespace(
        OPENAI_API_KEY="fake", OPENAI_API_URL="http://127.0.0.1:1", COHERE_API_KEY="fake",
        INPUT_DAFAULT_MAX_CHARACTERS=10, GENERATION_DAFAULT_MAX_TOKENS=5,
        GENERATION_DAFAULT_TEMPERATURE=0.1, VECTOR_DB_PATH="q", VECTOR_DB_DISTANCE_METHOD="cosine",
        EMBEDDING_MODEL_SIZE=4, VECTOR_DB_PGVEC_INDEX_THRESHOLD=50,
    )


@pytest.mark.parametrize("name", ["OPENAI", "COHERE"])
def test_llm_factory(config, name):
    provider = LLMProviderFactory(config).create(name)
    assert provider.process_text("x" * 50) == "x" * 10


@pytest.mark.parametrize("name", ["QDRANT", "PGVECTOR"])
def test_vectordb_factory(config, name, tmp_path, monkeypatch):
    factory = VectorDBProviderFactory(config, db_client=object())
    monkeypatch.setattr(factory.base_controller, "database_dir", str(tmp_path))
    assert factory.create(name).default_vector_size == 4


@pytest.mark.parametrize("kind, expected", [
    (DocumentTypeEnum.QUERY.value, "search_query"),
    (DocumentTypeEnum.DOCUMENT.value, "search_document"),
])
def test_cohere_embeds_queries_as_queries(config, kind, expected):
    provider = LLMProviderFactory(config).create("COHERE")
    provider.set_embedding_model("m", 1)
    sent = {}

    def embed(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(embeddings=SimpleNamespace(float=[[0.0]]))

    provider.client = SimpleNamespace(embed=embed)
    provider.embed_text("hi", document_type=kind)
    assert sent["input_type"] == expected


async def test_qdrant_build_and_swap(tmp_path):
    db = QdrantDBProvider(db_client=str(tmp_path), distance_method="cosine", default_vector_size=2)
    await db.connect()
    await db.create_collection("live", 2)
    await db.insert_many("live", ["old"], [[1.0, 0.0]], [{}], [1])
    await db.create_collection("build", 2, do_reset=True)
    await db.insert_many("build", ["a", "b"], [[1.0, 0.0], [0.0, 1.0]], [{}, {}], [2, 3])
    await db.replace_collection("build", "live")
    assert not await db.is_collection_existed("build")
    assert await db.get_indexed_chunk_ids("live") == {2, 3}
    assert (await db.search_by_vector("live", [0.0, 1.0], 1))[0].text == "b"
    await db.delete_records("live", [3])
    assert await db.get_indexed_chunk_ids("live") == {2}
