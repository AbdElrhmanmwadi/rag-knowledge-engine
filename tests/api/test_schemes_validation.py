import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from routes.schemes.data import processRequest
from routes.schemes.nlp import PushRequest, searchRequest
from routes.schemes.agent import AgentChatRequest
from routes.schemes.feedback import FeedbackRequest
from routes.schemes.translation import TranslationFileRequest
from routes.schemes.voice import TTSRequest


class TestProcessRequest:
    def test_defaults(self):
        req = processRequest()
        assert req.file_id is None
        assert req.chunk_size == 100
        assert req.overlap_size == 20
        assert req.do_reset == 0

    def test_with_file_id(self):
        req = processRequest(file_id="abc123", chunk_size=200, overlap_size=50, do_reset=1)
        assert req.file_id == "abc123"


class TestSearchRequest:
    def test_valid(self):
        req = searchRequest(text="hello world")
        assert req.text == "hello world"
        assert req.limit == 5
        assert req.stream is False

    def test_with_stream(self):
        req = searchRequest(text="test", stream=True, limit=10)
        assert req.stream is True
        assert req.limit == 10


class TestPushRequest:
    def test_defaults(self):
        req = PushRequest()
        assert req.do_reset == 0

    def test_with_reset(self):
        req = PushRequest(do_reset=1)
        assert req.do_reset == 1


class TestAgentChatRequest:
    def test_valid(self):
        req = AgentChatRequest(message="hello")
        assert req.message == "hello"
        assert req.stream is False
        assert req.session_id is None

    def test_empty_message_rejected(self):
        with pytest.raises(Exception):
            AgentChatRequest(message="")

    def test_message_too_long(self):
        with pytest.raises(Exception):
            AgentChatRequest(message="x" * 8001)

    def test_invalid_limit(self):
        with pytest.raises(Exception):
            AgentChatRequest(message="hello", limit=0)

    def test_limit_too_high(self):
        with pytest.raises(Exception):
            AgentChatRequest(message="hello", limit=51)

    def test_with_session_id(self):
        req = AgentChatRequest(message="hello", session_id=42)
        assert req.session_id == 42


class TestFeedbackRequest:
    def test_valid(self):
        req = FeedbackRequest(question="q?", answer="a", rating=1)
        assert req.rating == 1

    def test_negative_rating(self):
        req = FeedbackRequest(question="q?", answer="a", rating=-1)
        assert req.rating == -1

    def test_missing_required_fields(self):
        with pytest.raises(Exception):
            FeedbackRequest()


class TestTranslationFileRequest:
    def test_valid(self):
        req = TranslationFileRequest(project_id=1, file_id="file123")
        assert req.source_lang == "auto"
        assert req.target_lang is None

    def test_invalid_source_lang_string(self):
        with pytest.raises(Exception):
            TranslationFileRequest(project_id=1, file_id="file123", source_lang="string")

    def test_invalid_source_lang_null(self):
        with pytest.raises(Exception):
            TranslationFileRequest(project_id=1, file_id="file123", source_lang="null")

    def test_invalid_target_lang_undefined(self):
        with pytest.raises(Exception):
            TranslationFileRequest(project_id=1, file_id="file123", target_lang="undefined")

    def test_valid_lang_codes(self):
        req = TranslationFileRequest(project_id=1, file_id="file123", source_lang="en", target_lang="ar")
        assert req.source_lang == "en"
        assert req.target_lang == "ar"


class TestTTSRequest:
    def test_valid(self):
        req = TTSRequest(text="hello world")
        assert req.text == "hello world"
        assert req.format == "wav"

    def test_empty_text_rejected(self):
        with pytest.raises(Exception):
            TTSRequest(text="")

    def test_text_too_long(self):
        with pytest.raises(Exception):
            TTSRequest(text="x" * 4001)
