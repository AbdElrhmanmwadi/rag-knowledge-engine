"""Tell "the AI provider is out of quota or down" apart from a bug or a missing answer."""

from fastapi import Request, status
from fastapi.responses import JSONResponse

from helpers.streaming import is_rate_limit_error

LIMIT_MESSAGE = "The AI service has reached its usage limit. Please try again later."
DOWN_MESSAGE = "The AI service is not available right now. Please try again later."
CUT_OFF_MESSAGE = "The answer was cut off. Please try again."


class AIProviderUnavailable(Exception):
    """Raised to the client as a 503 with a message that says what is wrong."""


class AnswerCutOff(AIProviderUnavailable):
    """The provider's stream stopped before it said the answer was finished."""

    def __init__(self) -> None:
        super().__init__(CUT_OFF_MESSAGE)


def provider_error_message(exc: BaseException) -> str | None:
    """User-facing message when `exc` came from the AI provider being unavailable, else None."""
    if isinstance(exc, AIProviderUnavailable):
        return str(exc)
    if exc.__class__.__module__.split(".")[0] not in ("cohere", "openai"):
        return None
    if is_rate_limit_error(exc):
        return LIMIT_MESSAGE
    code = getattr(exc, "status_code", None)
    if (isinstance(code, int) and code >= 500) or "Connection" in exc.__class__.__name__ \
            or "Timeout" in exc.__class__.__name__:
        return DOWN_MESSAGE
    return None


def raise_if_provider_unavailable(exc: BaseException) -> None:
    message = provider_error_message(exc)
    if message:
        raise AIProviderUnavailable(message) from exc


async def provider_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Registered for the provider SDKs' error classes; anything else stays a 500."""
    message = provider_error_message(exc)
    if message is None:
        raise exc
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"signal": "ai_provider_unavailable", "message": message},
    )
