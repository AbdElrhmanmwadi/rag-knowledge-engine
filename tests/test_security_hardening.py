from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from helpers.db import to_asyncpg_url
from helpers.rate_limit import SlidingWindowLimiter, client_ip
from routes.schemes.data import processRequest
from routes.schemes.nlp import searchRequest


@pytest.mark.parametrize("key", ["", "short", "replace-with-a-strong-random-secret"])
@pytest.mark.parametrize("env", ["development", "production"])
def test_weak_jwt_key_is_rejected_everywhere(settings, key, env):
    values = settings.model_dump() | {"JWT_SECRET_KEY": key, "APP_ENV": env}
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        type(settings)(**values)


@pytest.mark.parametrize("url", [
    "postgres://u:p@h/db", "postgresql://u:p@h/db", "postgresql+psycopg2://u:p@h/db", "postgresql+asyncpg://u:p@h/db",
])
def test_database_url_uses_asyncpg(url):
    assert to_asyncpg_url(url) == "postgresql+asyncpg://u:p@h/db"


def test_limiter_blocks_then_recovers():
    now = [0.0]
    limiter = SlidingWindowLimiter(clock=lambda: now[0])
    for _ in range(3):
        limiter.hit("k", 3, 60)
    with pytest.raises(HTTPException) as exc:
        limiter.hit("k", 3, 60)
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 60
    limiter.hit("other", 3, 60)
    now[0] = 61
    limiter.hit("k", 3, 60)


def test_limiter_memory_is_bounded():
    limiter = SlidingWindowLimiter(max_keys=100)
    for i in range(1000):
        limiter.hit(str(i), 3, 60)
    assert len(limiter._hits) <= 100


@pytest.mark.parametrize("peer, header, expected", [
    ("172.18.0.5", "203.0.113.9", "203.0.113.9"),  # behind the reverse proxy
    ("8.8.8.8", "203.0.113.9", "8.8.8.8"),         # direct client cannot choose its address
    ("172.18.0.5", "garbage", "172.18.0.5"),
])
def test_client_ip(peer, header, expected):
    request = SimpleNamespace(client=SimpleNamespace(host=peer), headers={"x-real-ip": header})
    assert client_ip(request) == expected


def test_request_validation():
    assert searchRequest(text="x", limit=None).limit == 5
    for limit in (-1, 0, 201):
        with pytest.raises(ValidationError):
            searchRequest(text="x", limit=limit)
    assert processRequest(chunk_size=None, overlap_size=None).chunk_size == 100
    for sizes in ({"chunk_size": 100, "overlap_size": 100}, {"chunk_size": 0}, {"overlap_size": -1}):
        with pytest.raises(ValidationError):
            processRequest(**sizes)
