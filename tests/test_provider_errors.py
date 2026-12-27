import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
from cohere.errors import TooManyRequestsError
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from controllers.NLPController import NLPController
from helpers.provider_errors import (
    DOWN_MESSAGE,
    LIMIT_MESSAGE,
    AIProviderUnavailable,
    provider_error_handler,
    provider_error_message,
)

REQUEST = httpx.Request("POST", "https://provider.example/v1")


def openai_error(cls, code):
    return cls("x", response=httpx.Response(code, request=REQUEST), body=None)


class ProviderErrorTests(unittest.IsolatedAsyncioTestCase):
    def test_only_provider_outages_get_a_message(self):
        self.assertEqual(provider_error_message(TooManyRequestsError(body={})), LIMIT_MESSAGE)
        self.assertEqual(provider_error_message(openai_error(openai.RateLimitError, 429)), LIMIT_MESSAGE)
        self.assertEqual(provider_error_message(openai_error(openai.InternalServerError, 500)), DOWN_MESSAGE)
        self.assertEqual(provider_error_message(openai.APIConnectionError(request=REQUEST)), DOWN_MESSAGE)
        self.assertIsNone(provider_error_message(openai_error(openai.BadRequestError, 400)))
        self.assertIsNone(provider_error_message(ValueError("bug")))

    def test_client_gets_503_with_the_reason(self):
        app = FastAPI()
        app.add_exception_handler(openai.APIError, provider_error_handler)

        @app.get("/x")
        async def x():
            raise openai_error(openai.RateLimitError, 429)

        reply = TestClient(app).get("/x")
        self.assertEqual(reply.status_code, 503)
        self.assertEqual(reply.json()["message"], LIMIT_MESSAGE)

    async def test_answer_reports_the_outage_instead_of_no_answer(self):
        client = MagicMock()
        client.genarate_text.side_effect = TooManyRequestsError(body={})
        nlp = NLPController(
            embedding_client=MagicMock(), vectordb_client=AsyncMock(),
            generation_client=client, template_parser=MagicMock(),
        )
        nlp._build_rag_prompt = AsyncMock(return_value=("prompt", []))
        with self.assertRaises(AIProviderUnavailable):
            await nlp.answer_rag_question(query="q", project=MagicMock())


if __name__ == "__main__":
    unittest.main()
