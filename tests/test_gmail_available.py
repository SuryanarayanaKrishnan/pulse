"""GET /v1/email-connections/gmail/available tells "Gmail not set up" apart from a failure (#170)."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.main import create_app

REDIRECT = "https://api.example.com/v1/email-connections/gmail/callback"


async def _available(**over) -> tuple[int, dict]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: get_settings().model_copy(update=over)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.get("/v1/email-connections/gmail/available")
    return r.status_code, r.json()


async def test_not_configured_says_so_without_a_token():
    code, body = await _available(google_client_id="", google_client_secret="", google_redirect_uri="")
    assert code == 200
    assert body == {"available": False}


@pytest.mark.parametrize("missing", ["google_client_id", "google_client_secret", "google_redirect_uri"])
async def test_any_missing_google_setting_means_unavailable(missing):
    full = {
        "google_client_id": "synthetic-client",
        "google_client_secret": "synthetic-secret",
        "google_redirect_uri": REDIRECT,
        "oauth_state_secret": "s" * 40,
    }
    full[missing] = ""
    assert (await _available(**full))[1] == {"available": False}


async def test_configured_server_is_available_and_leaks_nothing():
    code, body = await _available(
        google_client_id="synthetic-client",
        google_client_secret="synthetic-secret",
        google_redirect_uri=REDIRECT,
        oauth_state_secret="s" * 40,
    )
    assert code == 200
    assert body == {"available": True}
