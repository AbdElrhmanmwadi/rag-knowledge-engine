import pytest

from controllers.NLPController import language_instruction


@pytest.mark.parametrize(
    ("question", "language"),
    [
        ("متى تفتح العيادة؟", "Arabic"),
        ("What does the PDF say?", "English"),
        ("ما محتوى ملف services.pdf؟", "Arabic"),
        ("Où se trouve la clinique, près d'ici ?", "the language of the question"),
    ],
)
def test_names_the_language_of_the_question(question, language):
    assert language_instruction(question).startswith(f"(Answer in {language}")
