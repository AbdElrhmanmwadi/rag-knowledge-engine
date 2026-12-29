"""End-to-end API tests on a real PostgreSQL + pgvector, with fake AI providers.

Set TEST_DATABASE_URL to a server where the user may create databases. A new database
is created for the run and dropped afterwards; existing databases are never touched.
"""
import asyncio
import os
import random
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import asyncpg
import httpx
import pytest
import pytest_asyncio

SERVER_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = [
    pytest.mark.skipif(not SERVER_URL, reason="TEST_DATABASE_URL is not set"),
    pytest.mark.asyncio(loop_scope="module"),
]
SRC = Path(__file__).resolve().parents[2] / "src"
PROJECT = 7


class FakeAI:
    """Stands in for the Cohere SDK client."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.calls = 0
        self.lengths = []
        self.delay = 0
        self.fail_after = None

    def embed(self, model, texts, input_type, embedding_types):
        self.calls += 1
        self.lengths += [len(t) for t in texts]
        time.sleep(self.delay)
        if self.fail_after is not None and self.calls > self.fail_after:
            raise RuntimeError("provider unavailable")
        vectors = []
        for text in texts:
            rng = random.Random(text)
            vectors.append([rng.gauss(0, 1) for _ in range(16)])
        return SimpleNamespace(embeddings=SimpleNamespace(float=vectors))

    def chat(self, **_):
        return SimpleNamespace(text="ANSWER", meta=None)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env(tmp_path_factory):
    name = f"rag_test_{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(SERVER_URL)
    await admin.execute(f"CREATE DATABASE {name}")
    url = SERVER_URL.rsplit("/", 1)[0] + "/" + name
    patch = pytest.MonkeyPatch()
    app = None
    try:
        # A brand-new, empty database is exactly what a first deployment has.
        subprocess.run(
            [sys.executable, "-m", "alembic", "-c", "alembic.ini.example", "upgrade", "head"],
            cwd=SRC / "models/db_schemes/minirag", env={**os.environ, "DATABASE_URL": url},
            check=True, capture_output=True, text=True,
        )
        for key, value in {
            "DATABASE_URL": url, "COHERE_API_KEY": "fake", "EMBEDDING_MODEL_ID": "e",
            "GENERATION_MODEL_ID": "g", "EMBEDDING_MODEL_SIZE": "16",
            "INPUT_DAFAULT_MAX_CHARACTERS": "1024", "GENERATION_DAFAULT_MAX_TOKENS": "50",
            "GENERATION_DAFAULT_TEMPERATURE": "0", "STT_WARMUP_ON_STARTUP": "false",
            "ANSWER_CACHE_ENABLED": "true", "STORAGE_ROOT": str(tmp_path_factory.mktemp("rag")),
        }.items():
            patch.setenv(key, value)
        from helpers.config import get_settings

        get_settings.cache_clear()
        import controllers.auth_controller as auth
        import main

        sent = {}

        async def fake_mail(to, token, settings):
            sent[to] = token

        patch.setattr(auth, "send_verification_email", fake_mail)
        patch.setattr(auth, "send_password_reset_email", fake_mail)
        app = main.app
        await main.startup_event()
        ai = FakeAI()
        app.embedding_client.client = app.generation_client.client = ai
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=60) as client:
            db = await asyncpg.connect(url)
            yield SimpleNamespace(app=app, client=client, db=db, ai=ai, mail=sent, auth=auth, patch=patch)
            await db.close()
    finally:
        if app is not None and hasattr(app, "db_engine"):
            await app.db_engine.dispose()
        patch.undo()
        from helpers.config import get_settings

        get_settings.cache_clear()
        await admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        await admin.close()


async def sign_up(env, name=None):
    name = name or "u" + uuid.uuid4().hex[:10]
    email = f"{name}@example.com"
    r = await env.client.post("/auth/register", json={"email": email, "username": name, "password": "password-1"})
    assert r.status_code == 200, r.text
    r = await env.client.get("/auth/verify-email", params={"token": env.mail[email]})
    assert r.status_code == 200, r.text
    r = await env.client.post("/auth/login", json={"email": email, "password": "password-1"})
    assert r.status_code == 200, r.text
    return email, {"Authorization": f"Bearer {r.json()['access_token']}"}, r.json()["refresh_token"]


@pytest_asyncio.fixture(loop_scope="module")
async def project(env):
    """A signed-in user with a server-created project holding one text file."""
    env.ai.reset()
    _, headers, _ = await sign_up(env)
    created = await env.client.post("/api/v1/projects", headers=headers)
    assert created.status_code == 201, created.text
    pid = created.json()["project_id"]
    body = "\n\n".join(f"Paragraph {i} " + "word " * 18 for i in range(120))
    file_id = await upload(env, headers, pid, "a.txt", body)
    return SimpleNamespace(id=pid, headers=headers, file_id=file_id)


async def upload(env, headers, pid, name, body):
    r = await env.client.post(
        f"/api/v1/data/upload/{pid}", headers=headers, files={"file": (name, body.encode(), "text/plain")}
    )
    assert r.status_code == 200, r.text
    return r.json()["file_id"]


async def process(env, p, **body):
    return await env.client.post(
        f"/api/v1/data/process/{p.id}", headers=p.headers, json={"chunk_size": 120, "overlap_size": 10, **body}
    )


async def push(env, p, **body):
    return await env.client.post(f"/api/v1/nlp/index/push/{p.id}", headers=p.headers, json=body)


async def chunk_count(env, p):
    return await env.db.fetchval("SELECT count(*) FROM chunks WHERE chunk_project_id=$1", p.id)


async def vector_count(env, p):
    return await env.db.fetchval(f"SELECT count(*) FROM collection_16_{p.id}")


# ---------------------------------------------------------------- auth

async def test_google_login_evicts_whoever_registered_the_address_first(env):
    email = "victim@example.com"
    await env.client.post("/auth/register", json={"email": email, "username": "evil", "password": "attacker-1"})
    env.patch.setattr(
        env.auth, "verify_google_id_token",
        lambda token, settings: SimpleNamespace(google_id="g1", email="Victim@Example.com"),
    )
    r = await env.client.post("/auth/google", json={"id_token": "x" * 120})
    assert r.status_code == 200, r.text
    assert await env.db.fetchval("SELECT count(*) FROM users WHERE lower(email)=$1", email) == 1
    r = await env.client.post("/auth/login", json={"email": email, "password": "attacker-1"})
    assert r.status_code == 403
    assert r.json()["detail"] == "This account uses Google sign-in"


async def test_email_case_does_not_create_a_second_account(env):
    email, _, _ = await sign_up(env)
    r = await env.client.post(
        "/auth/register", json={"email": email.upper(), "username": "other_name", "password": "password-1"}
    )
    assert r.status_code == 409
    r = await env.client.post("/auth/login", json={"email": email.upper(), "password": "password-1"})
    assert r.status_code == 200


async def test_refresh_tokens_are_hashed_and_rotated(env):
    _, _, token = await sign_up(env)
    assert await env.db.fetchval("SELECT count(*) FROM refresh_tokens WHERE token=$1", token) == 0

    async def refresh(value):
        return await env.client.post("/auth/refresh", json={"refresh_token": value})

    new = (await refresh(token)).json()["refresh_token"]
    assert new != token
    assert (await refresh(token)).status_code == 200, "a lost response must not sign the user out"
    await env.db.execute(
        "UPDATE refresh_tokens SET expires_at=now() - interval '1 second' "
        "WHERE token=encode(sha256(convert_to($1,'UTF8')),'hex')", token,
    )
    assert (await refresh(token)).status_code == 401
    assert (await refresh(new)).status_code == 200
    await env.client.post("/auth/logout", json={"refresh_token": new})
    # The rotated-out copy may live on for the grace period only.
    left = await env.db.fetchval(
        "SELECT count(*) FROM refresh_tokens WHERE token=encode(sha256(convert_to($1,'UTF8')),'hex')", new
    )
    assert left == 0


async def test_login_is_rate_limited(env):
    email, _, _ = await sign_up(env)
    body = {"email": email, "password": "wrong"}
    codes = [(await env.client.post("/auth/login", json=body)).status_code for _ in range(12)]
    assert codes == [401] * 10 + [429] * 2


async def test_reset_link_opens_a_working_form(env):
    email, _, _ = await sign_up(env)
    await env.client.post("/auth/request-password-reset", json={"email": email})
    token = env.mail[email]
    page = await env.client.get("/auth/reset-password", params={"token": token})
    assert page.status_code == 200
    assert token not in page.text
    assert "script-src 'nonce-" in page.headers["content-security-policy"]
    body = {"token": token, "new_password": "new-password-2"}
    assert (await env.client.post("/auth/reset-password", json=body)).status_code == 200
    r = await env.client.post("/auth/login", json={"email": email, "password": "new-password-2"})
    assert r.status_code == 200


# ---------------------------------------------------------------- processing

async def test_processing_twice_does_not_duplicate(env, project):
    first = (await process(env, project)).json()["inserted_chunks"]
    assert (await process(env, project)).status_code == 200
    assert await chunk_count(env, project) == first > 100


async def test_empty_file_is_skipped_and_reset_keeps_data_when_nothing_was_read(env, project):
    empty = await upload(env, project.headers, project.id, "empty.txt", "")
    r = await process(env, project, do_reset=1)
    assert r.status_code == 200
    assert (r.json()["processed_files"], r.json()["skipped_files"]) == (1, [empty])
    before = await chunk_count(env, project)
    r = await process(env, project, file_id=empty, do_reset=1)
    assert r.status_code == 400
    assert "empty or damaged" in r.json()["message"]
    assert await chunk_count(env, project) == before > 0


async def test_large_chunks_are_not_truncated_for_embedding(env, project):
    r = await process(env, project, chunk_size=3000, overlap_size=0)
    assert r.status_code == 200
    longest = await env.db.fetchval(
        "SELECT max(length(chunk_text)) FROM chunks WHERE chunk_project_id=$1", project.id
    )
    assert longest <= 1024


# ---------------------------------------------------------------- indexing

async def test_index_batches_and_is_incremental(env, project):
    total = (await process(env, project)).json()["inserted_chunks"]
    env.ai.reset()
    r = await push(env, project)
    assert (r.status_code, r.json()["indexed_chunks"]) == (200, total)
    assert env.ai.calls == -(-total // 96)
    env.ai.reset()
    assert (await push(env, project)).json()["indexed_chunks"] == 0
    assert env.ai.calls == 0
    extra = await upload(env, project.headers, project.id, "b.txt", "one more fact")
    await process(env, project, file_id=extra)
    assert (await push(env, project)).json()["indexed_chunks"] == 1
    assert await vector_count(env, project) == total + 1
    assert (await push(env, project, do_reset=1)).json()["indexed_chunks"] == total + 1


async def test_failed_rebuild_keeps_the_old_index(env, project):
    await process(env, project)
    await push(env, project)
    before = await vector_count(env, project)
    env.ai.reset()
    env.ai.fail_after = 1
    assert (await push(env, project, do_reset=1)).status_code == 400
    env.ai.reset()
    assert await vector_count(env, project) == before
    leftovers = await env.db.fetchval("SELECT count(*) FROM pg_tables WHERE tablename LIKE '%\\_build'")
    assert leftovers == 0


async def test_search_uses_the_vector_index_and_honours_large_limits(env, project):
    await process(env, project)
    await push(env, project)
    assert await env.db.fetchval(
        "SELECT count(*) FROM pg_indexes WHERE indexname=$1", f"collection_16_{project.id}_vector_idx"
    ) == 1
    r = await env.client.post(
        f"/api/v1/nlp/index/search/{project.id}", headers=project.headers, json={"text": "word", "limit": 100}
    )
    scores = [hit["score"] for hit in r.json()["search_result"]]
    assert len(scores) == 100
    assert scores == sorted(scores, reverse=True)
    await env.db.execute("SET enable_seqscan=off")
    plan = await env.db.fetch(
        f"EXPLAIN SELECT text FROM collection_16_{project.id} ORDER BY vector <=> $1::text::vector LIMIT 5",
        "[" + ",".join(["0.1"] * 16) + "]",
    )
    assert "_vector_idx" in "\n".join(row[0] for row in plan)


async def test_slow_embedding_does_not_block_other_requests(env, project):
    await process(env, project)
    await push(env, project)
    env.ai.delay = 0.8

    async def ping():
        await asyncio.sleep(0.1)
        started = time.perf_counter()
        await env.client.get("/api/v1/healthz")
        return time.perf_counter() - started, time.perf_counter()

    begun = time.perf_counter()
    search = env.client.post(
        f"/api/v1/nlp/index/search/{project.id}", headers=project.headers, json={"text": "slow"}
    )
    _, (_, finished) = await asyncio.gather(search, ping())
    env.ai.reset()
    assert finished - begun < 0.6


# ---------------------------------------------------------------- answers

async def test_answer_does_not_expose_the_prompt(env, project):
    await process(env, project)
    await push(env, project)
    r = await env.client.post(
        f"/api/v1/nlp/index/answer/{project.id}", headers=project.headers, json={"text": "hello"}
    )
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"signal", "answer"}


async def ask(env, p, headers=None):
    r = await env.client.post(
        f"/api/v1/agent/chat/{p.id}", headers=headers or p.headers, json={"message": "what is the salary?"}
    )
    assert r.status_code == 200, r.text
    return any(t["name"] == "cache_lookup" and t["status"] == "hit" for t in r.json()["tool_trace"])


async def test_cached_answers_are_dropped_when_the_project_changes(env, project):
    second = await upload(env, project.headers, project.id, "b.txt", "salary is 5")
    await process(env, project)
    await push(env, project)
    assert [await ask(env, project), await ask(env, project)] == [False, True]
    await env.client.delete(f"/api/v1/data/delete/{project.id}/{second}", headers=project.headers)
    assert await ask(env, project) is False
    assert await ask(env, project) is True
    await process(env, project)
    await push(env, project)
    assert await ask(env, project) is False


async def test_reused_project_id_never_sees_the_previous_owners_data(env, project):
    await process(env, project)
    await push(env, project)
    await ask(env, project)
    r = await env.client.delete(f"/api/v1/data/delete_all/{project.id}", headers=project.headers)
    assert r.status_code == 200
    assert await env.db.fetchval(
        "SELECT count(*) FROM pg_tables WHERE tablename=$1", f"collection_16_{project.id}"
    ) == 0
    _, other, _ = await sign_up(env)
    await upload(env, other, project.id, "x.txt", "hello")
    assert await ask(env, project, headers=other) is False


@pytest.mark.parametrize("path", ["99999999999", "0", "-1"])
async def test_out_of_range_ids_are_422(env, project, path):
    r = await env.client.get(f"/api/v1/nlp/index/info/{path}", headers=project.headers)
    assert r.status_code == 422
