from types import SimpleNamespace

import pytest

import main


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("https://app.example.com", True),
        ("http://localhost:5173", True),
        ("https://evil.example.com", False),
    ],
)
def test_only_the_web_app_and_local_development_are_allowed(monkeypatch, origin, allowed):
    settings = SimpleNamespace(FRONTEND_BASE_URL="https://app.example.com/")
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    middleware = main.WebAppCORSMiddleware(main.app, allow_origins=["http://localhost:5173"])
    assert middleware.is_allowed_origin(origin) is allowed
