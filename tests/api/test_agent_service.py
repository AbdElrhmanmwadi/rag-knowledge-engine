import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from services.agent_service import AgentService
from services.agent_tools import AgentToolResult


class FakeDocument:
    def __init__(self, text, score, meta_data=None):
        self.text = text
        self.score = score
        self.meta_data = meta_data or {}


class FakeTools:
    def __init__(self, documents=None, answer=None):
        self.documents = documents or []
        self.answer = answer
        self.search_calls = 0
        self.answer_calls = 0

    async def rag_search(self, project, query, limit, query_vector=None):
        self.search_calls += 1
        return AgentToolResult(
            name="rag_search",
            status="success",
            summary=f"Retrieved {len(self.documents)} document chunk(s)",
            data=self.documents,
        )

    async def rag_answer(self, project, query, limit, history=None, documents=None):
        self.answer_calls += 1
        return AgentToolResult(
            name="rag_answer",
            status="success" if self.answer else "empty",
            summary="Generated answer" if self.answer else "No answer",
            data=self.answer,
        )

    async def cache_lookup(self, project, query, threshold):
        return AgentToolResult(name="cache_lookup", status="miss", summary="no cache", data={})

    async def cache_store(self, project, query, answer, sources):
        return AgentToolResult(name="cache_store", status="success", summary="cached", data={})

    async def rewrite_query(self, query, history):
        return AgentToolResult(name="rewrite_query", status="success", summary="rewritten", data=query)


class TestAgentServiceGreetings:
    @pytest.mark.asyncio
    async def test_greeting_does_not_call_rag(self):
        tools = FakeTools()
        service = AgentService(tools=tools, default_limit=5)
        result = await service.run(project=object(), message="hello")
        assert "Ask me a question" in result["answer"]
        assert tools.search_calls == 0
        assert tools.answer_calls == 0

    @pytest.mark.asyncio
    async def test_hi_greeting(self):
        tools = FakeTools()
        service = AgentService(tools=tools, default_limit=5)
        result = await service.run(project=object(), message="hi")
        assert "Ask me a question" in result["answer"]


class TestAgentServiceRetrieval:
    @pytest.mark.asyncio
    async def test_empty_retrieval_returns_safe_answer(self):
        tools = FakeTools(documents=[])
        service = AgentService(tools=tools, default_limit=5)
        result = await service.run(project=object(), message="What is in this project?")
        assert result["sources"] == []
        assert "could not find relevant" in result["answer"]
        assert tools.search_calls == 1
        assert tools.answer_calls == 0

    @pytest.mark.asyncio
    async def test_successful_retrieval_and_answer(self):
        doc = FakeDocument(text="context", score=0.9, meta_data={"source": "test.pdf"})
        tools = FakeTools(documents=[doc], answer="The answer is yes.")
        service = AgentService(tools=tools, default_limit=5)
        result = await service.run(project=object(), message="What does the doc say?")
        assert result["answer"] == "The answer is yes."
        assert tools.search_calls == 1
        assert tools.answer_calls == 1


class TestAgentServiceSecurity:
    @pytest.mark.asyncio
    async def test_sources_do_not_include_file_paths(self):
        doc = FakeDocument(
            text="Project context",
            score=0.9,
            meta_data={
                "source": "report.pdf",
                "file_path": "C:/private/report.pdf",
                "path": "/private/report.pdf",
            },
        )
        tools = FakeTools(documents=[doc], answer="The project says yes.")
        service = AgentService(tools=tools, default_limit=5)
        result = await service.run(project=object(), message="What does the report say?")
        assert result["sources"][0]["metadata"] == {"source": "report.pdf"}
        assert "file_path" not in result["sources"][0]["metadata"]
        assert "path" not in result["sources"][0]["metadata"]
