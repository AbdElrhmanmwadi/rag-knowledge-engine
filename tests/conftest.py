import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def _stub_module(name):
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            mod = types.ModuleType(name)
            mod.__dict__.setdefault("__path__", [])
            sys.modules[name] = mod
    return sys.modules[name]


_HEAVY = [
    "langchain_community",
    "langchain_community.document_loaders",
    "langchain_text_splitters",
    "langchain_core",
    "langchain_core.documents",
    "cohere",
    "openai",
    "qdrant_client",
    "faster_whisper",
    "bson",
    "resend",
    "google",
    "google.auth",
    "google.oauth2",
    "google.oauth2.id_token",
]

for _m in _HEAVY:
    _stub_module(_m)

_ld = sys.modules["langchain_community.document_loaders"]
for _cls in ["PyMuPDFLoader", "BS4Loader", "BSHTMLLoader", "Docx2txtLoader",
             "UnstructuredExcelLoader", "CSVLoader", "TextLoader"]:
    if not hasattr(_ld, _cls):
        setattr(_ld, _cls, MagicMock())

_ts = sys.modules["langchain_text_splitters"]
for _cls in ["RecursiveCharacterTextSplitter", "MarkdownHeaderTextSplitter"]:
    if not hasattr(_ts, _cls):
        setattr(_ts, _cls, MagicMock())

_lc = sys.modules["langchain_core.documents"]
if not hasattr(_lc, "Document"):
    _lc.Document = MagicMock()

os.environ.setdefault("APP_NAME", "test")
os.environ.setdefault("APP_DESCRIPTION", "test")
os.environ.setdefault("APP_VERSION", "1.0.0")
os.environ.setdefault("FILE_MAX_SIZE", "10")
os.environ.setdefault("FILE_DEFAULT_CHUNK_SIZE", "1024")
os.environ.setdefault("POSTGRES_USERNAME", "test")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PORT", "5432")
os.environ.setdefault("POSTGRES_DB", "test")
os.environ.setdefault("GENERATION_BACKEND", "COHERE")
os.environ.setdefault("EMBEDDING_BACKEND", "COHERE")
os.environ.setdefault("TRANSLATION_ENGINE", "LIBRETRANSLATE")
os.environ.setdefault("VECTOR_DB_BACKEND", "PGVECTOR")
os.environ.setdefault("VECTOR_DB_PATH", "test")
os.environ.setdefault("VECTOR_DB_DISTANCE_METHOD", "cosine")
os.environ.setdefault("PRIMARY_LANG", "en")
os.environ.setdefault("DEFAULT_LANG", "en")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-that-is-long-enough-for-testing-purposes-1234567890")
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")


from helpers.config import Settings, get_settings


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    from helpers.rate_limit import auth_limiter

    auth_limiter.clear()
    yield


@pytest.fixture
def settings():
    return Settings(
        APP_NAME="test",
        APP_DESCRIPTION="test",
        APP_VERSION="1.0.0",
        FILE_MAX_SIZE=10,
        FILE_DEFAULT_CHUNK_SIZE=1024,
        POSTGRES_USERNAME="test",
        POSTGRES_PASSWORD="test",
        POSTGRES_HOST="localhost",
        POSTGRES_PORT=5432,
        POSTGRES_DB="test",
        GENERATION_BACKEND="COHERE",
        EMBEDDING_BACKEND="COHERE",
        TRANSLATION_ENGINE="LIBRETRANSLATE",
        VECTOR_DB_BACKEND="PGVECTOR",
        VECTOR_DB_PATH="test",
        VECTOR_DB_DISTANCE_METHOD="cosine",
        PRIMARY_LANG="en",
        DEFAULT_LANG="en",
        JWT_SECRET_KEY="test-secret-key-that-is-long-enough-for-testing-purposes-1234567890",
        GOOGLE_CLIENT_ID="test-client-id.apps.googleusercontent.com",
    )


@pytest.fixture
def mock_db():
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=None)
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.delete = AsyncMock()
    db.execute = AsyncMock()
    db.refresh = AsyncMock()
    return db


@pytest.fixture
def mock_app_state(settings):
    state = MagicMock()
    voice_controller = MagicMock()
    voice_controller.warm_up_stt = MagicMock()
    voice_controller.transcribe_file = MagicMock()
    voice_controller.synthesize_to_wav_bytes = MagicMock()
    voice_controller.unique_audio_path = MagicMock(return_value="/tmp/test_audio.wav")
    voice_controller.wav_bytes_to_base64 = MagicMock(return_value="dGVzdA==")
    state.voice_controller = voice_controller
    return state


@pytest.fixture
def mock_app_clients():
    clients = {
        "db_client": AsyncMock(),
        "generation_client": MagicMock(),
        "embedding_client": MagicMock(),
        "embedding_client.embedding_size": 384,
        "translation_provider": AsyncMock(),
        "vectordb_client": AsyncMock(),
        "template_parser": MagicMock(),
    }
    return clients
