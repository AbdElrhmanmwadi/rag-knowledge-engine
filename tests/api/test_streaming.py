import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from helpers.streaming import sse, split_sentences


class TestSSE:
    def test_basic_event(self):
        result = sse("delta", {"text": "hello"})
        assert "event: delta\n" in result
        assert 'data: {"text": "hello"}\n\n' in result

    def test_unicode_data(self):
        result = sse("delta", {"text": "مرحبا"})
        assert "مرحبا" in result

    def test_empty_data(self):
        result = sse("done", {})
        assert "event: done\n" in result
        assert 'data: {}\n\n' in result


class TestSplitSentences:
    def test_single_sentence(self):
        sentences, remainder = split_sentences("Hello world.")
        assert sentences == ["Hello world."]
        assert remainder == ""

    def test_multiple_sentences(self):
        sentences, remainder = split_sentences("Hello. World.")
        assert len(sentences) == 2
        assert remainder == ""

    def test_incomplete_sentence(self):
        sentences, remainder = split_sentences("Hello world")
        assert sentences == []
        assert remainder == "Hello world"

    def test_mixed_complete_and_incomplete(self):
        sentences, remainder = split_sentences("Hello. World")
        assert sentences == ["Hello."]
        assert remainder == " World"

    def test_arabic_question_mark(self):
        sentences, remainder = split_sentences("مرحبا؟")
        assert len(sentences) == 1
        assert remainder == ""

    def test_empty_string(self):
        sentences, remainder = split_sentences("")
        assert sentences == []
        assert remainder == ""

    def test_stray_punctuation_dropped(self):
        sentences, remainder = split_sentences("...")
        assert sentences == []
        assert remainder == ""
