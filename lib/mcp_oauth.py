"""Single-user OAuth 2.1 authorization server for the remote KitchenOS MCP connector.

claude.ai custom connectors sign in with OAuth: they discover this server's
metadata, register themselves (RFC 7591 dynamic client registration), send the
user's browser to ``/authorize`` with PKCE, and exchange the returned code for a
bearer token. The MCP SDK implements every protocol endpoint; this module is
the storage and the one human decision — the passphrase page at ``/login``.

Security model (one household, one owner):

- **The passphrase is the only way to mint a token.** It is stored as a scrypt
  hash in ``<state>/passphrase.json`` (mode 0600), set by the owner with
  ``remote_mcp_server.py set-passphrase``. With no passphrase set, every login
  is refused.
- **Redirect URIs are allowlisted at registration and again at authorize.**
  Only Claude's callbacks, plus loopback (for the MCP Inspector on this Mac).
  A loopback code lands on the owner's own machine, so it grants nothing to a
  remote party who registered it.
- **Failed logins lock the page.** ``MAX_FAILURES`` wrong passphrases inside
  ``FAILURE_WINDOW_S`` refuse every attempt — right or wrong — until the window
  passes. A stranger can therefore lock the owner out for 15 minutes, but can
  never brute-force the passphrase.
- **Only hashes of codes and tokens are stored.** Reading ``oauth.db`` does not
  yield a working credential.
- **Refresh tokens rotate.** Each refresh retires the old refresh token; revoking
  any token retires its whole grant family (access + refresh).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from html import escape
from pathlib import Path
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

CLAUDE_REDIRECTS = frozenset({
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})

CODE_TTL_S = 5 * 60
PENDING_TTL_S = 10 * 60
ACCESS_TTL_S = 60 * 60
REFRESH_TTL_S = 30 * 24 * 60 * 60
MAX_FAILURES = 5
FAILURE_WINDOW_S = 15 * 60
MAX_CLIENTS = 100
MIN_PASSPHRASE_LEN = 12

_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (client_id TEXT PRIMARY KEY, info TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS pending (id_hash TEXT PRIMARY KEY, client_id TEXT NOT NULL, params TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS codes (code_hash TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL,
    scopes TEXT NOT NULL, resource TEXT, family TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS failures (ts REAL NOT NULL);
"""


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def redirect_allowed(uri: str, allow_loopback: bool = True) -> bool:
    """Claude's callbacks exactly; loopback http(s) on any port/path when enabled."""
    if uri in CLAUDE_REDIRECTS:
        return True
    if not allow_loopback:
        return False
    parsed = urlparse(uri)
    return parsed.scheme in ("http", "https") and (parsed.hostname or "") in LOOPBACK_HOSTS


# ----- Passphrase -----

def set_passphrase(state_dir: Path, passphrase: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE_LEN:
        raise ValueError(f"Passphrase must be at least {MIN_PASSPHRASE_LEN} characters")
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(passphrase.encode(), salt=salt, **_SCRYPT)
    path = state_dir / "passphrase.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"salt": salt.hex(), "hash": digest.hex(),
                   **{k: v for k, v in _SCRYPT.items() if k != "maxmem"}}, fh)
    os.replace(tmp, path)


def passphrase_is_set(state_dir: Path) -> bool:
    return (state_dir / "passphrase.json").is_file()


def check_passphrase(state_dir: Path, passphrase: str) -> bool:
    try:
        stored = json.loads((state_dir / "passphrase.json").read_text())
    except (OSError, ValueError):
        return False
    digest = hashlib.scrypt(passphrase.encode(), salt=bytes.fromhex(stored["salt"]),
                            n=stored["n"], r=stored["r"], p=stored["p"], maxmem=_SCRYPT["maxmem"])
    return hmac.compare_digest(digest.hex(), stored["hash"])


# ----- Provider -----

class KitchenOSOAuthProvider:
    """OAuthAuthorizationServerProvider backed by a small SQLite file."""

    def __init__(self, state_dir: Path, issuer_url: str, allow_loopback_redirects: bool = True,
                 browser_url: str | None = None):
        self.state_dir = Path(state_dir)
        self.issuer_url = issuer_url.rstrip("/")
        # Where the owner's browser opens the sign-in page; may differ from the issuer
        # (see remote_mcp_server.browser_url_for).
        self.browser_url = (browser_url or issuer_url).rstrip("/")
        self.allow_loopback = allow_loopback_redirects
        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        self.db_path = self.state_dir / "oauth.db"
        with self._db() as db:
            db.executescript(_SCHEMA)
        os.chmod(self.db_path, 0o600)

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _purge(self, db: sqlite3.Connection) -> None:
        now = time.time()
        db.execute("DELETE FROM pending WHERE expires < ?", (now,))
        db.execute("DELETE FROM codes WHERE expires < ?", (now,))
        db.execute("DELETE FROM tokens WHERE expires < ?", (now,))
        db.execute("DELETE FROM failures WHERE ts < ?", (now - FAILURE_WINDOW_S,))

    # --- clients ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._db() as db:
            row = db.execute("SELECT info FROM clients WHERE client_id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["info"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        bad = [u for u in uris if not redirect_allowed(u, self.allow_loopback)]
        if not uris or bad:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="This KitchenOS server only accepts Claude's connector callback"
                + (f" (rejected: {', '.join(bad)})" if bad else ""),
            )
        with self._db() as db:
            (count,) = db.execute("SELECT COUNT(*) FROM clients").fetchone()
            if count >= MAX_CLIENTS:
                raise RegistrationError(error="invalid_client_metadata",
                                        error_description="Client registration limit reached")
            db.execute("INSERT OR REPLACE INTO clients VALUES (?, ?, ?)",
                       (client_info.client_id, client_info.model_dump_json(), time.time()))

    # --- authorize → login page ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not redirect_allowed(str(params.redirect_uri), self.allow_loopback):
            raise AuthorizeError(error="invalid_request", error_description="redirect_uri not allowed")
        request_id = secrets.token_urlsafe(32)
        with self._db() as db:
            self._purge(db)
            db.execute("INSERT INTO pending VALUES (?, ?, ?, ?)",
                       (_h(request_id), client.client_id, params.model_dump_json(),
                        time.time() + PENDING_TTL_S))
        return f"{self.browser_url}/login?request={request_id}"

    def _pending(self, db, request_id: str):
        row = db.execute("SELECT client_id, params, expires FROM pending WHERE id_hash = ?",
                         (_h(request_id or ""),)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        return row["client_id"], AuthorizationParams.model_validate_json(row["params"])

    def locked_out(self) -> bool:
        with self._db() as db:
            self._purge(db)
            (n,) = db.execute("SELECT COUNT(*) FROM failures").fetchone()
        return n >= MAX_FAILURES

    async def login_page(self, request_id: str, error: str | None = None) -> tuple[int, str]:
        with self._db() as db:
            pending = self._pending(db, request_id)
        if pending is None:
            return 400, _page("This sign-in link has expired. Go back to Claude and connect again.")
        client = await self.get_client(pending[0])
        name = (client.client_name if client else None) or "An app"
        dest = urlparse(str(pending[1].redirect_uri)).netloc
        return (401 if error else 200), _form(request_id, name, dest, error)

    async def submit_login(self, request_id: str, passphrase: str, approve: bool = True) -> tuple[str, int, str]:
        """Returns ("redirect", 302, url) or ("page", status, html)."""
        with self._db() as db:
            pending = self._pending(db, request_id)
        if pending is None:
            return "page", 400, _page("This sign-in link has expired. Go back to Claude and connect again.")
        client_id, params = pending
        if not approve:
            self._drop_pending(request_id)
            return "redirect", 302, construct_redirect_uri(
                str(params.redirect_uri), error="access_denied", state=params.state)
        if not passphrase_is_set(self.state_dir):
            return "page", 503, _page("No passphrase is set on this server yet. On the Mac, run "
                                      "<code>remote_mcp_server.py set-passphrase</code>.")
        if self.locked_out():
            return "page", 429, _page("Too many wrong passphrases. Try again in 15 minutes.")
        if not check_passphrase(self.state_dir, passphrase or ""):
            with self._db() as db:
                db.execute("INSERT INTO failures VALUES (?)", (time.time(),))
            status, html = await self.login_page(request_id, error="Wrong passphrase.")
            return "page", status, html
        code = secrets.token_urlsafe(32)
        auth_code = AuthorizationCode(
            code=code, scopes=params.scopes or ["kitchenos"], expires_at=time.time() + CODE_TTL_S,
            client_id=client_id, code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource, subject="owner",
        )
        with self._db() as db:
            db.execute("DELETE FROM pending WHERE id_hash = ?", (_h(request_id),))
            db.execute("INSERT INTO codes VALUES (?, ?, ?)",
                       (_h(code), auth_code.model_dump_json(), auth_code.expires_at))
        return "redirect", 302, construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    def _drop_pending(self, request_id: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM pending WHERE id_hash = ?", (_h(request_id),))

    # --- codes & tokens ---

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        with self._db() as db:
            row = db.execute("SELECT data, expires FROM codes WHERE code_hash = ?",
                             (_h(authorization_code),)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        code = AuthorizationCode.model_validate_json(row["data"])
        return code if code.client_id == client.client_id else None

    def _issue(self, db, client_id: str, scopes: list[str], resource: str | None, family: str) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = time.time()
        db.execute("INSERT INTO tokens VALUES (?, 'access', ?, ?, ?, ?, ?)",
                   (_h(access), client_id, " ".join(scopes), resource, family, now + ACCESS_TTL_S))
        db.execute("INSERT INTO tokens VALUES (?, 'refresh', ?, ?, ?, ?, ?)",
                   (_h(refresh), client_id, " ".join(scopes), resource, family, now + REFRESH_TTL_S))
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL_S,
                          refresh_token=refresh, scope=" ".join(scopes) or None)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        with self._db() as db:
            deleted = db.execute("DELETE FROM codes WHERE code_hash = ?",
                                 (_h(authorization_code.code),)).rowcount
            if not deleted:  # single use
                raise TokenError(error="invalid_grant", error_description="authorization code already used")
            return self._issue(db, client.client_id, authorization_code.scopes,
                               authorization_code.resource, secrets.token_hex(16))

    def _token_row(self, token: str, kind: str):
        with self._db() as db:
            row = db.execute("SELECT * FROM tokens WHERE token_hash = ? AND kind = ?",
                             (_h(token), kind)).fetchone()
        if not row or row["expires"] < time.time():
            return None
        return row

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        row = self._token_row(refresh_token, "refresh")
        if not row or row["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"],
                            scopes=row["scopes"].split(), expires_at=int(row["expires"]), subject="owner")

    async def exchange_refresh_token(self, client: OAuthClientInformationFull,
                                     refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        row = self._token_row(refresh_token.token, "refresh")
        if not row:
            raise TokenError(error="invalid_grant", error_description="refresh token expired or revoked")
        with self._db() as db:
            # Rotate: the presented refresh token and the family's old access tokens retire.
            db.execute("DELETE FROM tokens WHERE family = ?", (row["family"],))
            return self._issue(db, client.client_id, scopes or row["scopes"].split(),
                               row["resource"], row["family"])

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self._token_row(token, "access")
        if not row:
            return None
        return AccessToken(token=token, client_id=row["client_id"], scopes=row["scopes"].split(),
                           expires_at=int(row["expires"]), resource=row["resource"], subject="owner")

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._db() as db:
            row = db.execute("SELECT family FROM tokens WHERE token_hash = ?", (_h(token.token),)).fetchone()
            if row:
                db.execute("DELETE FROM tokens WHERE family = ?", (row["family"],))

    # --- operator helpers ---

    def revoke_all(self) -> int:
        with self._db() as db:
            n = db.execute("DELETE FROM tokens").rowcount
            db.execute("DELETE FROM codes")
            db.execute("DELETE FROM pending")
        return n

    def status(self) -> dict:
        with self._db() as db:
            self._purge(db)
            clients = db.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            grants = db.execute("SELECT COUNT(DISTINCT family) FROM tokens WHERE kind='refresh'").fetchone()[0]
            failures = db.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
        return {"passphrase_set": passphrase_is_set(self.state_dir), "registered_clients": clients,
                "active_grants": grants, "recent_failed_logins": failures,
                "locked_out": failures >= MAX_FAILURES}


# ----- HTML -----

_STYLE = """
body{font:16px/1.5 -apple-system,BlinkMacSystemFont,sans-serif;max-width:26rem;margin:12vh auto;padding:0 1.25rem;color:#1d1d1f}
h1{font-size:1.35rem;margin:0 0 .5rem}p{color:#555}
input[type=password]{width:100%;box-sizing:border-box;font-size:1rem;padding:.7rem;border:1px solid #bbb;border-radius:.5rem;margin:.75rem 0}
.row{display:flex;gap:.5rem}button{flex:1;font-size:1rem;padding:.7rem;border-radius:.5rem;border:1px solid #bbb;background:#fff;cursor:pointer}
button.primary{background:#1d1d1f;color:#fff;border-color:#1d1d1f}.err{color:#b00020;font-weight:600}
@media (prefers-color-scheme:dark){body{background:#111;color:#eee}p{color:#aaa}input,button{background:#222;color:#eee;border-color:#444}button.primary{background:#eee;color:#111}}
"""


def _page(message_html: str) -> str:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>KitchenOS</title><style>{_STYLE}</style></head><body>"
            f"<h1>KitchenOS</h1><p>{message_html}</p></body></html>")


def _form(request_id: str, client_name: str, dest: str, error: str | None) -> str:
    err = f"<p class=err role=alert>{escape(error)}</p>" if error else ""
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>Connect to KitchenOS</title><style>{_STYLE}</style></head><body>"
            f"<h1>Connect to KitchenOS</h1>"
            f"<p><strong>{escape(client_name)}</strong> wants to read and change your recipes, "
            f"meal plans, shopping lists and inventory. It will return to <strong>{escape(dest)}</strong>.</p>"
            f"{err}<form method=post action=login>"
            f"<input type=hidden name=request value='{escape(request_id, quote=True)}'>"
            f"<label for=pp>Passphrase</label>"
            f"<input id=pp type=password name=passphrase autocomplete=current-password autofocus required>"
            f"<div class=row><button class=primary type=submit name=action value=approve>Allow</button>"
            f"<button type=submit name=action value=deny formnovalidate>Deny</button></div>"
            f"</form></body></html>")
