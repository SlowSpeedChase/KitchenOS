#!/usr/bin/env python3
"""Remote KitchenOS MCP server — claude.ai / Claude app custom connector.

Streamable HTTP on loopback, OAuth 2.1 in front (lib/mcp_oauth.py). Public
HTTPS comes from Tailscale Funnel forwarding to the loopback port; the server
itself never listens on another interface.

    remote_mcp_server.py serve            # run (launchd: com.kitchenos.mcp-remote)
    remote_mcp_server.py set-passphrase   # owner sets the sign-in passphrase (prompted)
    remote_mcp_server.py status           # passphrase set? clients, live grants, lockout
    remote_mcp_server.py revoke-all       # sign every connector out

Environment:
    KITCHENOS_MCP_PUBLIC_URL   public origin, e.g. https://chases-mac-mini.taila69703.ts.net
                               (required for serve; also the OAuth issuer). Claude's servers
                               only reach port 443, so this is a portless origin.
    KITCHENOS_MCP_BROWSER_URL  origin of the sign-in page (/authorize, /login) that opens in
                               your browser. Default: the public origin on port 10000. On the
                               LAN/tailnet, 443 on this host is the Home Gateway's Caddy, so
                               the sign-in page must live where Tailscale answers (:10000).
    KITCHENOS_MCP_PORT         loopback port (default 8765)
    KITCHENOS_MCP_STATE_DIR    OAuth state + passphrase hash
                               (default ~/Library/Application Support/KitchenOS MCP/state)
    KITCHENOS_MCP_API_BASE     KitchenOS API (default http://localhost:5001)
    KITCHENOS_MCP_ALLOW_LOOPBACK_REDIRECTS  "0" to refuse loopback OAuth redirects (default on)
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DEFAULT_STATE_DIR = "~/Library/Application Support/KitchenOS MCP/state"
CLAUDE_ORIGINS = ["https://claude.ai", "https://claude.com"]

log = logging.getLogger("kitchenos.mcp_remote")
access_log = logging.getLogger("kitchenos.mcp_remote.access")

_METADATA_PREFIXES = ("/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource")


class PublicEdge:
    """ASGI wrapper for what the SDK app can't express.

    1. **Exact issuer.** RFC 8414 §3.3 requires the metadata ``issuer`` to equal
       the issuer the client derived. Clients that go straight to authorization-
       server metadata derive it from the MCP URL's origin (no trailing slash),
       but pydantic's AnyHttpUrl serialises the SDK's issuer as ``origin/``.
       claude.ai stops at that mismatch and reports "Couldn't reach". Both
       metadata documents are rewritten to the bare origin so every discovery
       path agrees.
    2. **Browser sign-in origin.** ``authorization_endpoint`` points at the
       browser origin (see ``browser_url_for``); every server-to-server endpoint
       stays on the issuer.
    3. **Access log.** One line per request: method, path (never the query —
       it carries login request ids), status, ms, forwarded client, User-Agent.
    """

    def __init__(self, app, issuer: str, browser_url: str | None = None):
        self.app = app
        self.issuer = issuer.rstrip("/")
        self.browser_url = (browser_url or issuer).rstrip("/")

    def _fix(self, body: bytes) -> bytes:
        try:
            doc = json.loads(body)
        except ValueError:
            return body
        if isinstance(doc.get("issuer"), str):
            doc["issuer"] = doc["issuer"].rstrip("/")
        if "authorization_endpoint" in doc:
            doc["authorization_endpoint"] = f"{self.browser_url}/authorize"
        if isinstance(doc.get("authorization_servers"), list):
            doc["authorization_servers"] = [u.rstrip("/") if isinstance(u, str) else u
                                            for u in doc["authorization_servers"]]
        return json.dumps(doc, separators=(",", ":")).encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        start = time.monotonic()
        path = scope.get("path", "")
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        rewrite = scope.get("method") == "GET" and path.startswith(_METADATA_PREFIXES)
        status = {"code": 0}
        held = {"start": None, "body": b""}

        async def _send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                if rewrite and message["status"] == 200:
                    held["start"] = message
                    return
            elif message["type"] == "http.response.body" and held["start"] is not None:
                held["body"] += message.get("body", b"")
                if message.get("more_body"):
                    return
                body = self._fix(held["body"])
                start_msg = held["start"]
                start_msg["headers"] = [(k, v) for k, v in start_msg["headers"]
                                        if k.lower() != b"content-length"] + [
                    (b"content-length", str(len(body)).encode())]
                await send(start_msg)
                await send({"type": "http.response.body", "body": body})
                return
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            access_log.info("%s %s %s %dms client=%s ua=%s", scope.get("method"), path, status["code"],
                            (time.monotonic() - start) * 1000,
                            headers.get("x-forwarded-for", "-"), headers.get("user-agent", "-")[:120])


def state_dir() -> Path:
    return Path(os.environ.get("KITCHENOS_MCP_STATE_DIR", DEFAULT_STATE_DIR)).expanduser()


def browser_url_for(public_url: str) -> str:
    """Default sign-in origin: the public origin on :10000 when it has no port of its own."""
    public_url = public_url.rstrip("/")
    return public_url if urlparse(public_url).port else f"{public_url}:10000"


def build_app(public_url: str, port: int, state: Path, allow_loopback: bool = True,
              browser_url: str | None = None):
    """The Starlette app: /mcp (bearer-protected), OAuth endpoints, /login, /healthz."""
    from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

    from lib.mcp_oauth import KitchenOSOAuthProvider
    from mcp_server import build_server

    public_url = public_url.rstrip("/")
    parsed = urlparse(public_url)
    if parsed.path not in ("", "/") or parsed.query or not parsed.hostname:
        raise SystemExit("KITCHENOS_MCP_PUBLIC_URL must be a bare origin like https://host:10000")
    host = parsed.hostname
    netloc = parsed.netloc
    browser_url = (browser_url or browser_url_for(public_url)).rstrip("/")
    browser = urlparse(browser_url)
    if browser.path not in ("", "/") or browser.query or not browser.hostname:
        raise SystemExit("KITCHENOS_MCP_BROWSER_URL must be a bare origin like https://host:10000")

    provider = KitchenOSOAuthProvider(state, issuer_url=public_url, allow_loopback_redirects=allow_loopback,
                                      browser_url=browser_url)
    server = build_server(
        remote=True,
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=public_url,
            resource_server_url=f"{public_url}/mcp",
            service_documentation_url=None,
            client_registration_options=ClientRegistrationOptions(enabled=True, default_scopes=["kitchenos"]),
            revocation_options=RevocationOptions(enabled=True),
        ),
        host="127.0.0.1",
        port=port,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted({netloc, host, browser.netloc, f"127.0.0.1:{port}", f"localhost:{port}"}),
            allowed_origins=[*CLAUDE_ORIGINS, public_url, browser_url, f"http://127.0.0.1:{port}",
                             f"http://localhost:{port}", "http://localhost:6274", "http://127.0.0.1:6274"],
        ),
    )

    security_headers = {
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' "
                                   + " ".join(CLAUDE_ORIGINS) + " http://localhost:* http://127.0.0.1:*; "
                                   "frame-ancestors 'none'",
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
    }

    @server.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request):
        if request.method == "GET":
            status, html = await provider.login_page(request.query_params.get("request", ""))
            return HTMLResponse(html, status_code=status, headers=security_headers)
        body = (await request.body())[:8192].decode("utf-8", "replace")
        form = {k: v[0] for k, v in parse_qs(body).items()}
        kind, status, payload = await provider.submit_login(
            form.get("request", ""), form.get("passphrase", ""), approve=form.get("action") != "deny")
        if kind == "redirect":
            log.info("login: approved=%s", form.get("action") != "deny")
            return RedirectResponse(payload, status_code=302, headers={"Cache-Control": "no-store"})
        log.warning("login: refused (%s)", status)
        return HTMLResponse(payload, status_code=status, headers=security_headers)

    @server.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request):
        return PlainTextResponse("ok")

    return server, provider, PublicEdge(server.streamable_http_app(), public_url, browser_url)


def cmd_serve(_args) -> int:
    import uvicorn

    public_url = os.environ.get("KITCHENOS_MCP_PUBLIC_URL")
    if not public_url:
        print("KITCHENOS_MCP_PUBLIC_URL is required (e.g. https://<mac>.ts.net:10000)", file=sys.stderr)
        return 2
    port = int(os.environ.get("KITCHENOS_MCP_PORT", "8765"))
    allow_loopback = os.environ.get("KITCHENOS_MCP_ALLOW_LOOPBACK_REDIRECTS", "1") != "0"
    _, provider, app = build_app(public_url, port, state_dir(), allow_loopback,
                                 os.environ.get("KITCHENOS_MCP_BROWSER_URL") or None)
    log.info("KitchenOS remote MCP on 127.0.0.1:%d — public %s/mcp — %s", port, public_url.rstrip("/"),
             json.dumps(provider.status()))
    try:
        from setproctitle import setproctitle
        setproctitle("kitchenos-mcp-remote")  # NOT a prefix of "kitchenos-api"
    except ImportError:
        pass
    # proxy_headers off: Funnel's X-Forwarded-* must not be trusted for anything.
    # access_log off: PublicEdge writes the richer line (timestamp, UA, client).
    uvicorn.run(app, host="127.0.0.1", port=port, proxy_headers=False, log_level="info",
                server_header=False, access_log=False)
    return 0


def cmd_set_passphrase(_args) -> int:
    from lib.mcp_oauth import MIN_PASSPHRASE_LEN, set_passphrase

    first = getpass.getpass(f"New KitchenOS connector passphrase (min {MIN_PASSPHRASE_LEN} chars): ")
    if getpass.getpass("Again: ") != first:
        print("Passphrases didn't match; nothing changed.", file=sys.stderr)
        return 1
    try:
        set_passphrase(state_dir(), first)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"Passphrase saved (scrypt hash) in {state_dir() / 'passphrase.json'}.")
    print("Existing connectors stay signed in; run 'revoke-all' to sign them out.")
    return 0


def _provider():
    from lib.mcp_oauth import KitchenOSOAuthProvider
    return KitchenOSOAuthProvider(state_dir(), issuer_url=os.environ.get("KITCHENOS_MCP_PUBLIC_URL", "http://localhost"))


def cmd_status(_args) -> int:
    print(json.dumps(_provider().status(), indent=2))
    return 0


def cmd_revoke_all(_args) -> int:
    n = _provider().revoke_all()
    print(f"Revoked {n} tokens. Connectors must sign in again.")
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, fn in (("serve", cmd_serve), ("set-passphrase", cmd_set_passphrase),
                     ("status", cmd_status), ("revoke-all", cmd_revoke_all)):
        sub.add_parser(name).set_defaults(fn=fn)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
