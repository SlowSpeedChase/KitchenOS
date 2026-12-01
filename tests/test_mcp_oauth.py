"""Single-user OAuth provider behind the remote MCP connector (lib/mcp_oauth.py)."""
import asyncio
import time
from urllib.parse import parse_qs, urlparse

import pytest
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from lib import mcp_oauth
from lib.mcp_oauth import KitchenOSOAuthProvider, redirect_allowed, set_passphrase

ISSUER = "https://kitchen.example.ts.net:10000"
GOOD = "correct horse battery"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def provider(tmp_path):
    set_passphrase(tmp_path, GOOD)
    return KitchenOSOAuthProvider(tmp_path, ISSUER)


def _client(cid="c1", redirect=CLAUDE_CB):
    return OAuthClientInformationFull(client_id=cid, redirect_uris=[AnyUrl(redirect)],
                                      client_name="Claude", token_endpoint_auth_method="none")


def _params(redirect=CLAUDE_CB, state="st8"):
    return AuthorizationParams(state=state, scopes=["kitchenos"], code_challenge="x" * 43,
                               redirect_uri=AnyUrl(redirect), redirect_uri_provided_explicitly=True,
                               resource=f"{ISSUER}/mcp")


def _request_id(login_url):
    return parse_qs(urlparse(login_url).query)["request"][0]


def _signed_in(provider, client=None):
    client = client or _client()
    run(provider.register_client(client))
    rid = _request_id(run(provider.authorize(client, _params())))
    kind, status, url = run(provider.submit_login(rid, GOOD))
    assert (kind, status) == ("redirect", 302)
    code = parse_qs(urlparse(url).query)["code"][0]
    loaded = run(provider.load_authorization_code(client, code))
    return client, run(provider.exchange_authorization_code(client, loaded))


class TestRedirectAllowlist:
    @pytest.mark.parametrize("uri", [CLAUDE_CB, "https://claude.com/api/mcp/auth_callback",
                                     "http://localhost:6274/oauth/callback", "http://127.0.0.1:9/cb"])
    def test_allowed(self, uri):
        assert redirect_allowed(uri)

    @pytest.mark.parametrize("uri", ["https://evil.example/cb", "https://claude.ai.evil.example/api/mcp/auth_callback",
                                     "https://claude.ai/other", "http://localhost.evil.example/cb"])
    def test_refused(self, uri):
        assert not redirect_allowed(uri)

    def test_loopback_can_be_disabled(self):
        assert not redirect_allowed("http://localhost:6274/cb", allow_loopback=False)

    def test_registration_rejects_foreign_redirect(self, provider):
        with pytest.raises(RegistrationError):
            run(provider.register_client(_client(redirect="https://evil.example/cb")))
        assert run(provider.get_client("c1")) is None

    def test_authorize_rechecks_redirect(self, provider):
        with pytest.raises(AuthorizeError):
            run(provider.authorize(_client(), _params(redirect="https://evil.example/cb")))

    def test_client_cap(self, provider, monkeypatch):
        monkeypatch.setattr(mcp_oauth, "MAX_CLIENTS", 2)
        run(provider.register_client(_client("a")))
        run(provider.register_client(_client("b")))
        with pytest.raises(RegistrationError):
            run(provider.register_client(_client("c")))


class TestLogin:
    def test_full_flow_issues_working_token(self, provider):
        client, token = _signed_in(provider)
        access = run(provider.load_access_token(token.access_token))
        assert access.client_id == client.client_id and access.resource == f"{ISSUER}/mcp"

    def test_redirect_carries_state(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params(state="abc"))))
        _, _, url = run(provider.submit_login(rid, GOOD))
        assert url.startswith(CLAUDE_CB) and parse_qs(urlparse(url).query)["state"] == ["abc"]

    def test_wrong_passphrase_issues_nothing(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        kind, status, html = run(provider.submit_login(rid, "nope nope nope"))
        assert (kind, status) == ("page", 401) and "Wrong passphrase" in html
        # The request survives a typo.
        assert run(provider.submit_login(rid, GOOD))[0] == "redirect"

    def test_lockout_refuses_even_correct_passphrase(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        for _ in range(mcp_oauth.MAX_FAILURES):
            run(provider.submit_login(rid, "wrong wrong wrong"))
        kind, status, _ = run(provider.submit_login(rid, GOOD))
        assert (kind, status) == ("page", 429)

    def test_no_passphrase_means_no_login(self, tmp_path):
        p = KitchenOSOAuthProvider(tmp_path, ISSUER)
        client = _client()
        run(p.register_client(client))
        rid = _request_id(run(p.authorize(client, _params())))
        assert run(p.submit_login(rid, "")) [:2] == ("page", 503)

    def test_unknown_request_refused(self, provider):
        assert run(provider.submit_login("forged", GOOD))[:2] == ("page", 400)

    def test_deny_returns_access_denied(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        kind, _, url = run(provider.submit_login(rid, "", approve=False))
        assert kind == "redirect" and "error=access_denied" in url

    def test_login_page_escapes_client_name(self, provider):
        client = _client()
        client.client_name = "<script>alert(1)</script>"
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        _, html = run(provider.login_page(rid))
        assert "<script>" not in html and "&lt;script&gt;" in html


class TestTokens:
    def test_code_is_single_use(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        code = parse_qs(urlparse(run(provider.submit_login(rid, GOOD))[2]).query)["code"][0]
        loaded = run(provider.load_authorization_code(client, code))
        run(provider.exchange_authorization_code(client, loaded))
        assert run(provider.load_authorization_code(client, code)) is None
        with pytest.raises(TokenError):
            run(provider.exchange_authorization_code(client, loaded))

    def test_code_bound_to_client(self, provider):
        client = _client()
        run(provider.register_client(client))
        rid = _request_id(run(provider.authorize(client, _params())))
        code = parse_qs(urlparse(run(provider.submit_login(rid, GOOD))[2]).query)["code"][0]
        assert run(provider.load_authorization_code(_client("other"), code)) is None

    def test_refresh_rotates(self, provider):
        client, token = _signed_in(provider)
        rt = run(provider.load_refresh_token(client, token.refresh_token))
        new = run(provider.exchange_refresh_token(client, rt, []))
        assert run(provider.load_refresh_token(client, token.refresh_token)) is None
        assert run(provider.load_access_token(token.access_token)) is None
        assert run(provider.load_access_token(new.access_token)) is not None

    def test_revoke_kills_family(self, provider):
        client, token = _signed_in(provider)
        access = run(provider.load_access_token(token.access_token))
        run(provider.revoke_token(access))
        assert run(provider.load_refresh_token(client, token.refresh_token)) is None

    def test_expired_access_token_refused(self, provider, monkeypatch):
        _, token = _signed_in(provider)
        real = time.time
        monkeypatch.setattr(mcp_oauth.time, "time", lambda: real() + mcp_oauth.ACCESS_TTL_S + 1)
        assert run(provider.load_access_token(token.access_token)) is None

    def test_only_hashes_at_rest(self, provider, tmp_path):
        _, token = _signed_in(provider)
        raw = (tmp_path / "oauth.db").read_bytes()
        assert token.access_token.encode() not in raw and token.refresh_token.encode() not in raw

    def test_revoke_all(self, provider):
        _, token = _signed_in(provider)
        assert provider.revoke_all() == 2
        assert run(provider.load_access_token(token.access_token)) is None


def test_passphrase_minimum_and_file_mode(tmp_path):
    with pytest.raises(ValueError):
        set_passphrase(tmp_path, "short")
    set_passphrase(tmp_path, GOOD)
    assert (tmp_path / "passphrase.json").stat().st_mode & 0o777 == 0o600
    assert GOOD not in (tmp_path / "passphrase.json").read_text()
    assert mcp_oauth.check_passphrase(tmp_path, GOOD)
    assert not mcp_oauth.check_passphrase(tmp_path, GOOD + "x")
