import asyncio
import io
import json
import sys
from pathlib import Path

import docx
import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from helpers.provider_errors import AIProviderUnavailable
from controllers.TranslationController import TranslationController
from stores.translation import documents
from stores.translation.providers import LLMTranslateProvider as module
from stores.translation.providers.LLMTranslateProvider import LLMTranslateProvider
from stores.translation.TranslationExceptions import TranslationException


class RateLimitError(AIProviderUnavailable):
    status_code = 429


class FakeClient:
    """Answers with every string prefixed by "ت "; `faults` replace the first answers."""

    def __init__(self, faults=()):
        self.faults, self.prompts = list(faults), []

    def genarate_text(self, prompt, max_output_tokens=None, temperature=None):
        self.prompts.append(prompt)
        if self.faults:
            fault = self.faults.pop(0)
            if isinstance(fault, Exception):
                raise fault
            return fault
        if "JSON object" in prompt:
            return '{"clinic": "عيادة"}'
        items = json.loads(prompt[prompt.rindex("\n\n[") + 2:])
        return "```json\n" + json.dumps(["ت " + item for item in items], ensure_ascii=False) + "\n```"


def translate(client, data, name, target="ar"):
    provider = LLMTranslateProvider(client, retry_delays=(0, 0))
    return docx.Document(io.BytesIO(asyncio.run(provider.translate_file(data, name, "en", target))))


def texts(document):
    return [p.text for p in document.paragraphs if p.text]


def make_pdf():
    pdf = fitz.open()
    for number in range(4):
        page = pdf.new_page()
        page.insert_text((72, 40), "Clinic handbook", fontsize=9)
        page.insert_text((300, 800), str(number + 1), fontsize=9)
        page.insert_text((72, 120), f"Chapter {'ABCD'[number]}", fontsize=20)
        page.insert_textbox((72, 150, 400, 260), "The clinic opens every day and closes early on "
                            "Thursday so that the staff can meet and plan the next week.", fontsize=11)
        page.insert_text((72, 300), "• Bring your card", fontsize=11)
        page.insert_text((72, 318), "• Come early", fontsize=11)
    return pdf.tobytes()


def test_pdf_becomes_clean_word_document():
    document = translate(FakeClient(), make_pdf(), "a.pdf")
    lines = texts(document)
    assert lines[:4] == [
        "ت Chapter A",
        "ت The clinic opens every day and closes early on Thursday so that the staff can meet and plan the next week.",
        "ت Bring your card",
        "ت Come early",
    ]
    assert len(lines) == 16  # no page headers or numbers
    styles = [p.style.name for p in document.paragraphs[:4]]
    assert styles == ["Heading 1", "Normal", "List Bullet", "List Bullet"]
    assert 'w:bidi' in document.element.xml


def test_word_file_keeps_its_layout():
    source = docx.Document()
    source.add_heading("Hours", 1)
    paragraph = source.add_paragraph()
    paragraph.add_run("Note: ").bold = True
    paragraph.add_run("closed on Friday")
    source.add_table(1, 2).cell(0, 1).text = "Price"
    source.add_paragraph("2026")
    output = io.BytesIO()
    source.save(output)
    result = translate(FakeClient(), output.getvalue(), "a.docx")
    assert texts(result) == ["ت Hours", "ت Note: closed on Friday", "2026"]
    assert result.tables[0].cell(0, 1).text == "ت Price"
    assert result.paragraphs[0].style.name == "Heading 1"


def test_translation_to_english_removes_right_to_left():
    source = docx.Document()
    source.add_paragraph("مرحبا بكم")
    documents.set_direction(source, "ar")
    output = io.BytesIO()
    source.save(output)
    result = translate(FakeClient(), output.getvalue(), "a.docx", target="en")
    assert "w:bidi/" not in result.element.xml


@pytest.mark.parametrize("name,data,expected", [
    ("a.txt", "First line\nSecond line\n\n- item", ["ت First line", "ت Second line", "ت item"]),
    ("a.md", "# Title\n\nBody", ["ت Title", "ت Body"]),
    ("a.html", "<style>x</style><h2>Title</h2><ul><li>One <b>two</b></li></ul>", ["ت Title", "ت One two"]),
])
def test_text_formats(name, data, expected):
    assert texts(translate(FakeClient(), data.encode(), name)) == expected


def test_csv_becomes_a_table_and_repeats_are_sent_once():
    client = FakeClient()
    table = translate(client, b"Name,Day\nOmar,Monday\nLina,Monday", "a.csv").tables[0]
    assert [cell.text for cell in table.rows[2].cells] == ["ت Lina", "ت Monday"]
    assert client.prompts[0].count("Monday") == 1


def test_wrong_count_splits_the_batch():
    client = FakeClient(['["one"]', "not json"])
    assert texts(translate(client, b"First\nSecond\nThird", "a.txt")) == ["ت First", "ت Second", "ت Third"]


def test_long_documents_share_a_glossary(monkeypatch):
    monkeypatch.setattr(module, "BATCH_ITEMS", 1)
    client = FakeClient()
    translate(client, b"The clinic\nThe garden", "a.txt")
    assert "clinic = عيادة" in client.prompts[1] + client.prompts[2]
    assert sum("clinic = عيادة" in prompt for prompt in client.prompts) == 1


def test_rate_limit_is_retried_then_reported():
    assert texts(translate(FakeClient([RateLimitError("limit")]), b"Hello", "a.txt")) == ["ت Hello"]
    with pytest.raises(TranslationException, match="limit"):
        translate(FakeClient([RateLimitError("limit")] * 3), b"Hello", "a.txt")


def test_file_without_text_is_refused():
    pdf = fitz.open()
    pdf.new_page()
    client = FakeClient()
    with pytest.raises(TranslationException, match="No text"):
        translate(client, pdf.tobytes(), "scan.pdf")
    assert not client.prompts


def test_download_name_has_the_new_extension():
    controller = TranslationController.__new__(TranslationController)
    assert controller._build_translated_file_name("ab12cd34ef56_My_file.pdf", "ar", ".docx") == "My_file_ar_translated.docx"
