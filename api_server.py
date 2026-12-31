#!/usr/bin/env python3
"""Simple API server for iOS Shortcuts integration."""

from flask import Flask, request, jsonify, send_file, render_template, g, has_request_context
from markupsafe import escape
from urllib.parse import quote, urlsplit
from youtube_transcript_api import YouTubeTranscriptApi
from googleapiclient.discovery import build
import functools
import ipaddress
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import warnings
from datetime import date, timedelta
from pathlib import Path
from dotenv import load_dotenv

from lib.shopping_list_generator import (
    format_qty as shopping_list_format_qty,
    generate_shopping_list,
    parse_shopping_list_file,
    SHOPPING_LISTS_PATH,
)
from lib.web_origin import web_origin
from lib.backup import create_backup
from lib.recipe_index import get_recipe_index
from lib.meal_plan_parser import (
    flatten_to_recipes,
    parse_meal_plan,
    rebuild_meal_plan_markdown,
)
from lib.meal_nutrition import meal_nutrition
from lib.recipe_parser import parse_recipe_file, extract_my_notes, parse_recipe_body
from lib import recipe_refresh, nutrition_quality
# Imported at module scope on purpose: lib.boot.BOOT_TIME is captured on first
# import, so importing it lazily inside a route would record the time of that
# request and report every stale server as fresh. See lib/boot.py.
from lib import boot  # noqa: F401  (imported for its import-time side effect)
from templates.recipe_template import format_recipe_markdown
from templates.meal_plan_template import (
    format_week_heading,
    format_week_range,
    generate_meal_plan_markdown,
)
from lib.ingredient_validator import validate_ingredients
from lib.ingredient_cleaner import clean_ingredient_list
from lib.seasonality import match_ingredients_to_seasonal, get_peak_months
from lib.nutrition_engine import calculate_recipe_nutrition
from lib import nutrition_store, pairings
from lib import cook_sweep, meal_loader, pantry as pantry_module, paths, staple_links, task_extractor
from lib.browser_handoff import BrowserHandoffStore, CapacityExceeded, COOKIE_TTL
from lib.safe_paths import (
    ROLLING, contained_markdown, parse_iso_week, parse_list_key, shopping_list_path,
)
from lib.serving_ledger import MEALS as SLOT_VOCAB
from recipe_sources import parse_recipe_from_text

load_dotenv()
warnings.filterwarnings('ignore', message='urllib3 v2 only supports OpenSSL 1.1.1+')

YOUTUBE_API_KEY = os.getenv('YOUTUBE_API_KEY')
OBSIDIAN_RECIPES_PATH = paths.recipes_dir()
_RECIPES_ENV_AT_IMPORT = os.environ.get("KITCHENOS_VAULT")
MEAL_PLANS_PATH = paths.meal_plans_dir()
VAULT_NAME = paths.vault_root().name

app = Flask(__name__)


def _loopback(address):
    try:
        ip = ipaddress.ip_address(address)
        return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback
    except ValueError:
        return False


def _local_client():
    # Only Caddy's immediate loopback socket can assert a forwarded client.
    # Use the nearest hop; never a client-supplied leftmost address in a chain.
    if not _loopback(request.remote_addr or ""):
        return False
    forwarded = request.headers.get("X-Forwarded-For")
    return forwarded is None or _loopback(forwarded.rsplit(",", 1)[-1].strip())


browser_handoff_store = BrowserHandoffStore()
_VIEW_DATA_ENDPOINTS = frozenset({
    "api_recipe_detail", "api_recipes", "api_meal_plan_get", "api_week_board",
    "api_meals_list", "api_macro_targets", "api_use_it_up",
    "get_cooking_availability", "get_planning_calendar",
})
_VIEW_PAGE_ENDPOINTS = frozenset({"recipe_detail_page", "meal_planner"})
_VIEW_BOOTSTRAP_ENDPOINTS = frozenset({"browser_open_page", "static"})


def _open_access():
    """Explicit owner opt-out of token and browser-session gates."""
    return os.environ.get("KITCHENOS_AUTH_MODE") == "open"


def _valid_explicit_bearer():
    """One bearer rule shared by the existing decorator and viewing guard."""
    token = os.environ.get("KITCHENOS_API_TOKEN")
    supplied = request.headers.get("Authorization", "")
    return bool(token and hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()))


def _browser_origin():
    """Recover HTTPS only through the existing, narrowly trusted local gateway.

    Caddy preserves Host and supplies one external host/scheme pair. Require
    both hosts and the scheme to exactly match the validated configured origin;
    arbitrary LAN callers and forwarded header chains cannot assert HTTPS.
    Direct HTTP(S) origins keep their existing behavior. This does not change
    the separate nearest-hop client authorization rule in _local_client().
    """
    direct_origin = request.host_url.rstrip('/')
    if not _loopback(request.remote_addr or ""):
        return direct_origin
    try:
        configured = web_origin()
    except ValueError:
        return direct_origin
    origin = urlsplit(configured)
    if (origin.scheme == 'https'
            and request.headers.get('X-Forwarded-Proto') == 'https'
            and request.headers.get('X-Forwarded-Host') == origin.netloc
            and request.host == origin.netloc):
        return configured
    return direct_origin


def _token_fingerprint():
    return hashlib.sha256(os.environ.get("KITCHENOS_API_TOKEN", "").encode()).hexdigest()


@app.before_request
def restrict_browser_view():
    """Apply the marker before loopback exemptions or legacy ungated handlers."""
    if _open_access() or "kitchenos_view" not in request.cookies or _valid_explicit_bearer():
        return None
    g.browser_view_marked = True
    g.browser_view_grant = browser_handoff_store.authorize(
        request.cookies.get("kitchenos_view"), _browser_origin(), _token_fingerprint())
    if request.endpoint == "exchange_browser_handoff":
        return None  # Its one-use code and same-origin checks authorize renewal.
    safe = request.method in ("GET", "HEAD")
    if safe and request.endpoint in (_VIEW_BOOTSTRAP_ENDPOINTS | _VIEW_PAGE_ENDPOINTS):
        return None
    if g.browser_view_grant is None:
        return jsonify(error="browser_session_expired"), 401
    if safe and request.endpoint in (_VIEW_DATA_ENDPOINTS | {"serve_recipe_image"}):
        return None
    return jsonify(error="read_only_browser_session"), 403


@app.after_request
def protect_browser_response(response):
    if (getattr(g, "browser_view_marked", False) or _valid_explicit_bearer()
            or request.endpoint in (_VIEW_DATA_ENDPOINTS | _VIEW_PAGE_ENDPOINTS
                | {"browser_open_page", "create_browser_handoff", "exchange_browser_handoff", "serve_recipe_image"})):
        response.headers['Cache-Control'] = 'no-store'
        response.vary.add('Cookie')
        response.vary.add('Authorization')
    if request.endpoint == 'browser_open_page':
        response.headers['Referrer-Policy'] = 'no-referrer'
    return response


def require_token(view):
    """Gate remote API callers; a marked browser is governed by the global guard."""
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        if _open_access():
            return view(*args, **kwargs)
        if getattr(g, "browser_view_grant", None) and request.endpoint in _VIEW_DATA_ENDPOINTS:
            return view(*args, **kwargs)
        if _valid_explicit_bearer():
            return view(*args, **kwargs)
        if not os.environ.get("KITCHENOS_API_TOKEN") or _local_client():
            return view(*args, **kwargs)
        return jsonify({"error": "Unauthorized"}), 401
    return wrapper


def _browser_view_config():
    grant = getattr(g, "browser_view_grant", None)
    marked = getattr(g, "browser_view_marked", False)
    return {"state": "expired" if marked and grant is None else "active",
            "readOnly": marked, "expires_at": grant.expires_at if grant else None}


def _inject_browser_view_config(html):
    config = json.dumps(_browser_view_config()).replace('<', '\\u003c')
    return html.replace('</head>', '<script type="application/json" id="browser-view-config">'
                        + config + '</script>\n</head>', 1)


def _handoff_destination(data):
    if not isinstance(data, dict):
        raise ValueError('Invalid destination')
    if data.get('kind') == 'recipe' and set(data) == {'kind', 'name'}:
        name = data['name']
        if (not isinstance(name, str) or not name.strip() or name in ('.', '..')
                or any(c in name for c in '/\\\x00') or any(ord(c) < 32 for c in name)):
            raise ValueError('Invalid recipe name')
        path = contained_markdown(_resolve_recipes_dir(), name + '.md')
        if not path.is_file():
            raise FileNotFoundError('Recipe not found')
        return '/recipe/' + quote(name, safe='')
    if data.get('kind') == 'meal_plan' and set(data) == {'kind', 'date'}:
        value = data['date']
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError('Invalid date')
        day = date.fromisoformat(value)
        iso = day.isocalendar()
        return f'/meal-planner?week={iso.year:04d}-W{iso.week:02d}&date={value}&view=calendar'
    raise ValueError('Invalid destination')


@app.route('/api/browser-handoffs', methods=['POST'])
@require_token
def create_browser_handoff():
    try:
        destination = _handoff_destination(request.get_json(silent=True))
        issued = browser_handoff_store.issue(destination, _browser_origin(), _token_fingerprint())
    except ValueError:
        return jsonify(error='Invalid destination'), 400
    except FileNotFoundError:
        return jsonify(error='Recipe not found'), 404
    except CapacityExceeded:
        return jsonify(error='Browser handoff capacity reached'), 429
    return jsonify(handoff_path='/browser/open#code=' + issued.code, expires_at=issued.expires_at)


@app.route('/api/browser-handoffs/exchange', methods=['POST'])
def exchange_browser_handoff():
    if (request.headers.get('Origin') != _browser_origin() or not request.is_json
            or request.headers.get('Sec-Fetch-Site') not in (None, 'same-origin')):
        return jsonify(error='Same-origin JSON request required'), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'code'}:
        return jsonify(error='Invalid browser handoff'), 401
    try:
        grant = browser_handoff_store.exchange(data['code'], _browser_origin(), _token_fingerprint())
    except CapacityExceeded:
        return jsonify(error='Browser handoff capacity reached'), 429
    if grant is None:
        return jsonify(error='Invalid browser handoff'), 401
    response = jsonify(redirect_path=grant.redirect_path, expires_at=grant.expires_at)
    response.set_cookie('kitchenos_view', grant.session_id, max_age=COOKIE_TTL,
                        httponly=True, samesite='Strict', secure=_browser_origin().startswith('https://'), path='/')
    return response


@app.route('/browser/open', methods=['GET'])
def browser_open_page():
    # No shared chrome or third-party resources on the fragment-bearing page.
    return Path(app.root_path, 'templates', 'browser_open.html').read_text(), 200, {'Content-Type': 'text/html'}


from lib.cooking_availability import register_routes as register_calendar_routes
register_calendar_routes(app, require_token)
from lib.planning_calendar import register_routes as register_planning_calendar_routes
register_planning_calendar_routes(app, require_token)
from lib.apple_integration.routes import register_routes as register_apple_routes
register_apple_routes(app, require_token, _local_client)


_recipe_cache = {"data": None, "timestamp": 0}
_recipe_ingredient_cache = {"data": None, "timestamp": 0}
RECIPE_CACHE_TTL = 300  # 5 minutes


def _home_link_html() -> str:
    """Return the shared, accessible route back to the web app home page."""
    return '''
<style>
  .ko-home-nav { display: flex; align-items: center; min-height: 44px;
                 box-sizing: border-box; padding: 0 1rem;
                 background: var(--surface); border-bottom: 1px solid var(--line); }
  .ko-home-link { display: inline-flex; align-items: center; min-height: 44px;
                  color: var(--app-kitchenos); font-weight: 650;
                  text-decoration: none; }
  .ko-home-link:hover { text-decoration: underline; text-underline-offset: .2em; }
  .ko-home-link:focus-visible { outline: 2px solid; outline-offset: 2px;
                                border-radius: .25rem; }
  @media print { .ko-home-nav { display: none !important; } }
</style>
<nav class="ko-home-nav" aria-label="Primary">
  <a class="ko-home-link" href="/"><span aria-hidden="true">&#8592;&nbsp;</span>KitchenOS Home</a>
</nav>
'''


def _html_page(title: str, body: str, extra_css: str = "") -> str:
    """The one <head> for every page api_server builds in Python.

    Six pages used to hand-roll their own, which is how they stayed
    light-only while the templates moved onto the design language. The
    guard in tests/test_theme_tokens.py asserts this is the only page
    with a doctype declaration in the file.
    """
    style = f"<style>{extra_css}</style>" if extra_css else ""
    return f'''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#f4ede3" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0f1116" media="(prefers-color-scheme: dark)">
<title>{title}</title>
<link rel="stylesheet" href="/static/tokens.css">
<link rel="stylesheet" href="/static/kitchenos.css">
<style>
  body {{ font-family: var(--font-body); background: var(--bg);
         background-image: var(--dots);
         background-size: var(--dot-size) var(--dot-size);
         color: var(--ink); padding: 2rem 1.5rem; max-width: 600px;
         margin: 0 auto; -webkit-text-size-adjust: 100%; }}
  .card {{ background: var(--surface); background-image: var(--grain);
          border: 1px solid var(--line); border-radius: var(--radius-box);
          padding: 1rem; }}
  .card.ok {{ background: var(--tint-done); border-color: var(--edge-done); }}
  .card.bad {{ background: var(--tint-alert); border-color: var(--edge-alert); }}
  .card.info {{ background: var(--tint-accent); border-color: var(--edge-accent); }}
  .card.warn {{ background: var(--tint-warning); border-color: var(--edge-warning); }}
  .card.ok strong {{ color: var(--done); }}
  .card.bad strong {{ color: var(--alert); }}
  a {{ color: var(--app-kitchenos); }}
  .btn {{ display: inline-block; padding: 12px 20px; border: 1px solid var(--line);
         border-radius: var(--radius-box); text-decoration: none; color: var(--ink); }}
</style>
{style}
</head>
<body>
{_home_link_html()}
{body}
</body>
</html>'''


def error_page(message: str) -> str:
    """Generate simple HTML error page.

    The message is escaped here (call sites pass raw text, often str(e));
    escaping already-escaped Markup is a no-op.
    """
    return _html_page("KitchenOS", f'''
<div class="card bad"><strong>Error</strong><br>{escape(message)}</div>
<p><a class="btn" href="obsidian://open?vault={VAULT_NAME}">Return to Obsidian</a></p>
''')


def _inject_after_body(html: str, snippet: str) -> str:
    """Splice snippet in immediately after the opening <body ...> tag.

    String splice, not regex/replace — the snippet contains regex/format
    metacharacters. Falls back to prepending if there is no <body> tag.

    The search starts after ``</head>`` because a template may *write about*
    the tag before opening it: meal_planner.html explains the safety chrome in a
    CSS comment naming the literal ``<body>``, and matching that comment
    spliced the injected safety chrome into the stylesheet, where the browser
    dropped it. The planner then rendered without its stale-code warning.
    """
    lower = html.lower()
    head_end = lower.find('</head>')
    search_from = head_end + len('</head>') if head_end != -1 else 0
    idx = lower.find('<body', search_from)
    if idx == -1:
        return snippet + html
    close = html.find('>', idx)
    if close == -1:
        return snippet + html
    return html[:close + 1] + snippet + html[close + 1:]



#: Re-stat the source tree at most this often. A page load should not walk ~70
#: files; staleness is measured in hours, so a few seconds of lag costs nothing.
_STALE_CHECK_TTL_S = 15
_stale_cache = {"checked_at": 0.0, "html": ""}


def _stale_banner_html() -> str:
    """A loud strip on every page when the server is running superseded code.

    This lives in the page chrome rather than only on `/system-health` because
    of how the failure actually presents: on 2026-08-22 a stale server wrote a
    corrupt plate scale from the *planner*, and every surface looked normal. A
    warning you have to navigate to is a warning you read after the damage. The
    banner is injected by `_serve_page`, so registering a new
    page (which that function is already mandatory for) opts it in for free.

    Never raises: a health probe that 500s the page it is warning about is the
    same class of bug it exists to catch.
    """
    now = time.time()
    if now - _stale_cache["checked_at"] < _STALE_CHECK_TTL_S:
        return _stale_cache["html"]
    html = ""
    try:
        from lib import health_assertions
        check = health_assertions.check_server_freshness()
        if check["status"] == health_assertions.FAILING:
            html = (
                '<div role="alert" style="position:sticky;top:0;z-index:2147483001;'
                'background:var(--alert);color:var(--text-on-accent);font:600 13px/1.4 '
                "-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
                'padding:10px 14px;">'
                # str(): escape() returns Markup, and `str + Markup` dispatches to
                # Markup.__radd__, which escapes the LEFT operand. Without this the
                # banner escapes itself, then — via _inject_after_body — the entire
                # page, which is served as 260KB of visible HTML source. Verified live.
                '&#9888;&#65039; Serving stale code &mdash; ' + str(escape(check["detail"])) +
                '. Writes may be wrong. Restart: '
                '<code style="background:rgba(255,255,255,.2);padding:1px 5px;'
                'border-radius:4px;">launchctl kickstart -k gui/$(id -u)/com.kitchenos.api</code>'
                '</div>')
    except Exception:
        pass
    _stale_cache.update(checked_at=now, html=html)
    return html


#: Pages that never get the command bar: printouts (nothing to tap) and the
#: Siri handoff page (it exists only to redirect). Read-only browser sessions
#: are skipped at request time in _serve_page — they cannot write anyway.
COMMAND_BAR_SKIP = frozenset({
    "print_week.html", "print_cooking_packet.html", "recipe_card.html",
    "browser_open.html",
})


def _command_bar_html() -> str:
    return ('<link rel="stylesheet" href="/static/command-bar.css">'
            '<script src="/static/command-bar.js" defer></script>')


#: The phone tab bar: (label, emoji, href, path prefixes that light the tab up).
#: Shown only below 640px by static/mobile.css; desktop never sees it. No tab
#: points at "/" — the Home link is the one route there (test_page_chrome).
MOBILE_TABS = (
    ("Plan", "🗓️", "/meal-planner",
     ("/meal-planner", "/meal-calendar", "/plan-week", "/current/meal-plan", "/prep")),
    ("List", "🛒", "/current/shopping-list", ("/current/shopping-list",)),
    ("Inventory", "🧊", "/review", ("/review", "/receipt-paste")),
    ("Recipes", "📖", "/cook-now", ("/cook-now", "/recent", "/recipe/", "/add-recipe")),
)

_VIEWPORT_META = re.compile(r'<meta\s+name="viewport"\s+content="([^"]*)"\s*/?>', re.I)


def _ensure_viewport(html: str) -> str:
    """Every page gets width=device-width, initial-scale=1, viewport-fit=cover.

    Existing tokens (the planner's user-scalable=no) are kept; only what is
    missing is added, so desktop rendering is untouched.
    """
    m = _VIEWPORT_META.search(html)
    if not m:
        meta = ('<meta name="viewport" content="width=device-width, '
                'initial-scale=1, viewport-fit=cover">')
        head = re.search(r'<head[^>]*>', html, re.I)
        return (html[:head.end()] + meta + html[head.end():]) if head else meta + html
    tokens = [t.strip() for t in m.group(1).split(',') if t.strip()]
    keys = {t.split('=')[0].strip().lower() for t in tokens}
    for key, value in (('width', 'device-width'), ('initial-scale', '1'),
                       ('viewport-fit', 'cover')):
        if key not in keys:
            tokens.append(f'{key}={value}')
    return (html[:m.start()] + f'<meta name="viewport" content="{", ".join(tokens)}">'
            + html[m.end():])


def _mobile_css_html() -> str:
    return '<link rel="stylesheet" href="/static/mobile.css">'


def _tabbar_html() -> str:
    path = request.path if has_request_context() else ''
    tabs = []
    for label, icon, href, prefixes in MOBILE_TABS:
        current = ' aria-current="page"' if any(path.startswith(p) for p in prefixes) else ''
        tabs.append(f'<a class="ko-tab" href="{href}"{current}>'
                    f'<span class="ko-tab-icon" aria-hidden="true">{icon}</span>'
                    f'<span class="ko-tab-label">{label}</span></a>')
    return '<nav class="ko-tabbar" aria-label="Sections">' + ''.join(tabs) + '</nav>'


def _serve_page(
    template_filename: str,
    extra_replacements: list[tuple[str, str]] | None = None,
) -> str:
    """Read a template, apply replacements, and inject global safety chrome."""
    html = open(f'templates/{template_filename}').read()
    for old, new in (extra_replacements or []):
        html = html.replace(old, new)
    if template_filename != 'home.html' and 'href="/"' not in html:
        html = _inject_after_body(html, _home_link_html())
    if template_filename in ('recipe_detail.html', 'meal_planner.html') and has_request_context():
        html = _inject_browser_view_config(html)
        if _browser_view_config()['state'] == 'expired':
            return html
    html = _inject_after_body(html, _stale_banner_html())
    read_only = has_request_context() and _browser_view_config()['readOnly']
    if template_filename not in COMMAND_BAR_SKIP:
        # Phone layout: viewport, the mobile stylesheet (after the page's own
        # <style> so it wins ties), and — for writable sessions — the tab bar.
        html = _ensure_viewport(html)
        head_end = html.lower().find('</head>')
        if head_end >= 0:
            html = html[:head_end] + _mobile_css_html() + html[head_end:]
        if not read_only:
            end = html.lower().rfind('</body>')
            html = html[:end] + _tabbar_html() + html[end:] if end >= 0 \
                else html + _tabbar_html()
    if template_filename not in COMMAND_BAR_SKIP and not read_only:
        # The LAST </body>: body text can contain the literal tag (a <pre> of HTML).
        end = html.lower().rfind('</body>')
        html = html[:end] + _command_bar_html() + html[end:] if end >= 0 \
            else html + _command_bar_html()
    return html


def success_page(message: str, filename: str) -> str:
    """Generate simple HTML success page."""
    from urllib.parse import quote
    encoded_filename = quote(filename, safe='')
    return _html_page("KitchenOS", f'''
<div class="card ok"><strong>Success</strong><br>{message}</div>
<p><a class="btn" href="obsidian://open?vault={VAULT_NAME}&file=Recipes/{encoded_filename}">Return to {filename}</a></p>
''')


def inject_my_notes(content: str, notes: str) -> str:
    """Replace the My Notes placeholder with preserved notes."""
    placeholder = "<!-- Your personal notes, ratings, and modifications go here -->"
    return content.replace(placeholder, notes)


def youtube_parser(input_str):
    """Extract video ID from URL and detect Shorts.

    Returns:
        dict with keys:
            - video_id: str
            - is_short: bool (True if /shorts/ URL)
    """
    # Handle Shorts URLs
    match = re.search(r'youtube\.com/shorts/([^?&/]+)', input_str)
    if match:
        return {'video_id': match.group(1), 'is_short': True}
    # Handle youtu.be short URLs
    match = re.search(r'youtu\.be/([^?&]+)', input_str)
    if match:
        return {'video_id': match.group(1), 'is_short': False}
    # Handle standard YouTube URLs
    match = re.search(r'v=([^&]+)', input_str)
    if match:
        return {'video_id': match.group(1), 'is_short': False}
    return {'video_id': input_str, 'is_short': False}


def get_video_description(video_id, is_short=False):
    """Fetch video description. Uses yt-dlp for Shorts, YouTube API for regular videos."""
    if is_short:
        return get_video_description_ytdlp(video_id, is_short=True)

    try:
        youtube = build('youtube', 'v3', developerKey=YOUTUBE_API_KEY)
        request = youtube.videos().list(part='snippet', id=video_id)
        response = request.execute()

        if 'items' in response and len(response['items']) > 0:
            return response['items'][0]['snippet']['description']
        return None
    except Exception as e:
        return f"[Error fetching description: {e}]"


def get_video_description_ytdlp(video_id, is_short=False):
    """Fetch video description using yt-dlp (for Shorts)."""
    import yt_dlp

    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'extract_flat': False,
    }

    if is_short:
        url = f"https://www.youtube.com/shorts/{video_id}"
    else:
        url = f"https://www.youtube.com/watch?v={video_id}"

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return info.get('description', '')
    except Exception as e:
        return f"[Error fetching description: {e}]"


def get_transcript(video_id):
    """Fetch transcript from YouTube."""
    try:
        api = YouTubeTranscriptApi()
        try:
            transcript_data = api.fetch(video_id, languages=['en'])
        except:
            transcript_data = api.fetch(video_id)

        return ' '.join([segment.text for segment in transcript_data])
    except Exception:
        return None


@app.route('/transcript', methods=['GET', 'POST'])
def get_video_info():
    """Main endpoint - accepts URL via GET param or POST body."""
    if request.method == 'POST':
        data = request.get_json(force=True, silent=True) or {}
        url = data.get('url') or request.form.get('url')
    else:
        url = request.args.get('url')

    if not url:
        return jsonify({'error': 'No URL provided'}), 400

    parsed = youtube_parser(url)
    video_id = parsed['video_id']
    is_short = parsed['is_short']

    # Build the output blob
    output_parts = []

    # Get transcript
    transcript = get_transcript(video_id)
    if transcript:
        output_parts.append("TRANSCRIPT:")
        output_parts.append(transcript)
    else:
        output_parts.append("TRANSCRIPT: No transcript available")

    output_parts.append("")  # blank line

    # Get description (uses yt-dlp for Shorts)
    description = get_video_description(video_id, is_short=is_short)
    if description:
        output_parts.append("DESCRIPTION:")
        output_parts.append(description)
    else:
        output_parts.append("DESCRIPTION: No description available")

    combined_text = '\n'.join(output_parts)

    return jsonify({
        'text': combined_text,
        'video_id': video_id,
        'is_short': is_short
    })


@app.route('/health', methods=['GET'])
def health():
    """Health check endpoint."""
    from lib import today as clock
    body = {'status': 'ok'}
    if clock.pinned():
        body['pinned_today'] = clock.pinned()
    response = jsonify(body)
    release = os.environ.get('KITCHENOS_RELEASE_SHA', '')
    if re.fullmatch(r'[0-9a-f]{40}', release):
        response.headers['X-KitchenOS-Release'] = release
    return response


@app.route('/api/recipes', methods=['GET'])
@require_token
def api_recipes():
    """Return recipe metadata for meal planner sidebar.

    Optional query params:
        ingredient: case-insensitive substring. When provided, only recipes
            whose ingredient list contains a match are returned.
        include_ingredients: when set to "1" or "true", the full recipe index
            is returned with ingredient_items on each row.
    """
    ingredient = request.args.get("ingredient", "").strip()
    now = time.time()

    if ingredient:
        cache = _recipe_ingredient_cache
        if cache["data"] is None or (now - cache["timestamp"]) > RECIPE_CACHE_TTL:
            cache["data"] = get_recipe_index(OBSIDIAN_RECIPES_PATH, include_ingredients=True)
            cache["timestamp"] = now
        term = ingredient.lower()
        matches = [
            r for r in cache["data"]
            if any(term in item.lower() for item in r.get("ingredient_items", []))
        ]
        return jsonify(matches)

    if request.args.get("include_ingredients", "").strip() in ("1", "true"):
        cache = _recipe_ingredient_cache
        if cache["data"] is None or (now - cache["timestamp"]) > RECIPE_CACHE_TTL:
            cache["data"] = get_recipe_index(OBSIDIAN_RECIPES_PATH, include_ingredients=True)
            cache["timestamp"] = now
        return jsonify(cache["data"])

    if _recipe_cache["data"] is None or (now - _recipe_cache["timestamp"]) > RECIPE_CACHE_TTL:
        _recipe_cache["data"] = get_recipe_index(OBSIDIAN_RECIPES_PATH)
        _recipe_cache["timestamp"] = now
    return jsonify(_recipe_cache["data"])


@app.route('/api/recipes/by-ingredients', methods=['POST'])
@require_token
def api_recipes_by_ingredients():
    """Rank recipes by how many of the given ingredients they share.

    Body JSON: {"ingredients": [str, ...], "limit": int (optional, default 15)}.
    Reuses the meal-suggester overlap scoring. Returns matches sorted by score desc,
    excluding zero-overlap recipes.
    """
    from lib.meal_suggester import normalize_ingredient, rank_candidates, load_pantry_staples

    data = request.get_json(force=True, silent=True) or {}
    ingredients = data.get("ingredients") or []
    if not ingredients:
        return jsonify({"error": "ingredients (a non-empty list) is required"}), 400

    target = {normalize_ingredient(i) for i in ingredients if str(i).strip()}
    pantry = load_pantry_staples()
    candidates = get_recipe_index(OBSIDIAN_RECIPES_PATH, include_ingredients=True)
    ranked = rank_candidates(candidates, target, pantry, limit=int(data.get("limit", 15)))
    matches = [
        {"name": r["name"], "score": r["score"], "shared_ingredients": r["shared_ingredients"]}
        for r in ranked if r["score"] > 0
    ]
    return jsonify({"matches": matches})


@app.route('/api/recipes/save', methods=['POST'])
def api_recipe_save():
    """Save a recipe from structured JSON data (e.g., from Claude conversation)."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Request body required"}), 400

    recipe_name = data.get('recipe_name')
    if not recipe_name:
        return jsonify({"error": "recipe_name is required"}), 400

    try:
        safe_name = re.sub(r'[<>:"/\\|?*/]', '', recipe_name)
        safe_name = ' '.join(safe_name.split()).title()
        filepath = (OBSIDIAN_RECIPES_PATH / f"{safe_name}.md").resolve()
        if not filepath.is_relative_to(OBSIDIAN_RECIPES_PATH.resolve()):
            return jsonify({"error": "Invalid recipe name"}), 400

        # Checked before any work, so a bad name saves nothing. Saving over a
        # recipe without mentioning pairings keeps the ones it has.
        if data.get('pairs_with') is None:
            data['pairs_with'] = pairings.stored(filepath)
        else:
            try:
                data['pairs_with'] = pairings.resolve(
                    data['pairs_with'], OBSIDIAN_RECIPES_PATH, safe_name)
            except pairings.PairingError as exc:
                return jsonify({"error": str(exc)}), 400

        # Validate ingredients
        if data.get('ingredients'):
            data['ingredients'] = clean_ingredient_list(validate_ingredients(
                data['ingredients'], verbose=False
            ))

        # Match seasonal ingredients
        seasonal_matches = match_ingredients_to_seasonal(
            data.get('ingredients', [])
        )
        data['seasonal_ingredients'] = seasonal_matches
        data['peak_months'] = get_peak_months(seasonal_matches)

        # Calculate nutrition (servings raw → engine flags null instead of hiding it)
        nutrition_store.estimate_into(data)

        # Set source metadata
        data.setdefault('source', 'claude')
        data.setdefault('needs_review', False)

        # Generate markdown
        markdown = format_recipe_markdown(
            data,
            video_url=data.get('source_url', ''),
            video_title='',
            channel=data.get('source_channel', ''),
        )

        # Save to Obsidian
        OBSIDIAN_RECIPES_PATH.mkdir(parents=True, exist_ok=True)
        if filepath.exists():
            create_backup(filepath)

        filepath.write_text(markdown, encoding='utf-8')

        # Invalidate recipe cache
        _recipe_cache["data"] = None

        return jsonify({
            "status": "success",
            "recipe_name": recipe_name,
            "file": safe_name + ".md",
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/recipes/import-text', methods=['POST'])
def api_recipe_import_text():
    """Parse a free-text recipe (e.g. pasted from a chat assistant) and save it.

    Body JSON: {"text": str (required), "title": str (optional), "source": str (optional)}.
    The raw text is parsed by Ollama (un-gated) into the recipe schema, enriched,
    and saved through the same conventions as /api/recipes/save. The original text
    is preserved in a collapsible "Import Source" block so a bad parse can be
    corrected later. Backs Selene's /webhook/api/recipe forward.
    """
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Request body required"}), 400

    text = (data.get('text') or '').strip()
    if not text:
        return jsonify({"error": "text is required"}), 400

    title = (data.get('title') or '').strip()
    source = (data.get('source') or 'selene').strip()

    try:
        recipe = parse_recipe_from_text(text, title=title)
        if not recipe or not recipe.get('recipe_name'):
            return jsonify({
                "error": "Could not parse a recipe from the provided text"
            }), 422

        recipe['source'] = source
        recipe.setdefault('needs_review', False)
        recipe_name = recipe['recipe_name']

        # Validate ingredients
        if recipe.get('ingredients'):
            recipe['ingredients'] = clean_ingredient_list(validate_ingredients(
                recipe['ingredients'], verbose=False
            ))

        # Match seasonal ingredients
        seasonal_matches = match_ingredients_to_seasonal(recipe.get('ingredients', []))
        recipe['seasonal_ingredients'] = seasonal_matches
        recipe['peak_months'] = get_peak_months(seasonal_matches)

        # Calculate nutrition (servings raw → engine flags null instead of hiding it)
        nutrition_store.estimate_into(recipe)

        # Generate markdown, then preserve the original pasted text for later correction.
        markdown = format_recipe_markdown(
            recipe,
            video_url='',
            video_title='',
            channel=data.get('source_channel', ''),
        )
        import_section = (
            "## Import Source\n\n"
            "<details>\n"
            "<summary>Original text imported via Selene</summary>\n\n"
            "```\n"
            f"{text}\n"
            "```\n\n"
            "</details>"
        )
        markdown = markdown.rstrip() + "\n\n" + import_section + "\n"

        # Save to Obsidian
        OBSIDIAN_RECIPES_PATH.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r'[<>:"/\\|?*/]', '', recipe_name)
        safe_name = ' '.join(safe_name.split()).title()
        filepath = (OBSIDIAN_RECIPES_PATH / f"{safe_name}.md").resolve()
        if not filepath.is_relative_to(OBSIDIAN_RECIPES_PATH.resolve()):
            return jsonify({"error": "Invalid recipe name"}), 400

        if filepath.exists():
            create_backup(filepath)

        filepath.write_text(markdown, encoding='utf-8')

        # Invalidate recipe cache
        _recipe_cache["data"] = None

        return jsonify({
            "status": "success",
            "recipe_name": recipe_name,
            "file": safe_name + ".md",
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _resolve_recipes_dir() -> Path:
    """Resolve the recipes directory for the current request.

    Older tests patch ``api_server.OBSIDIAN_RECIPES_PATH`` directly via
    ``unittest.mock.patch`` (env var untouched). Newer tests use the
    ``tmp_vault`` fixture, which monkeypatches the ``KITCHENOS_VAULT`` env
    var instead — the module-level ``OBSIDIAN_RECIPES_PATH`` constant was
    already captured at import time (from the repo's real .env-configured
    vault) and won't see that change.

    Compare the current env var against the value captured at import
    (``_RECIPES_ENV_AT_IMPORT``): if it changed, a test has monkeypatched
    ``KITCHENOS_VAULT``, so recompute fresh via ``paths.recipes_dir()`` to
    pick it up. If unchanged, fall back to the module constant, which
    respects a direct ``unittest.mock.patch`` of it. This differs from
    ``lib.week_view.recipe_base_servings``, which always calls
    ``paths.recipes_dir()`` fresh regardless of env state.
    """
    if os.environ.get("KITCHENOS_VAULT") != _RECIPES_ENV_AT_IMPORT:
        return paths.recipes_dir()
    return OBSIDIAN_RECIPES_PATH


def _annotate_stock(ingredients: list[dict]) -> list[dict]:
    """Copy of ``ingredients`` with each entry marked in-stock or not.

    Adds two keys per ingredient:
        ``in_stock``  True / False, or **None when there's nothing to check
                      against** — an empty inventory would otherwise render the
                      whole recipe as "you have none of this", which is a claim
                      about the kitchen rather than about the data.
        ``have``      the matched row as "3 lb", for a tooltip; None when unmatched.

    Presence, not sufficiency — see ``pantry.stock_for_ingredients``. Never
    raises: a DB that won't open leaves the page rendering an uncoloured
    ingredient list, which is what it did before this existed.
    """
    try:
        pantry = pantry_module.load_pantry()
    except Exception:
        pantry = []
    if not pantry:
        return [{**ing, "in_stock": None, "have": None} for ing in ingredients]

    matches = pantry_module.stock_for_ingredients(
        [ing.get("item", "") for ing in ingredients], pantry)
    annotated = []
    for ing, match in zip(ingredients, matches):
        have = None
        if match:
            have = shopping_list_format_qty(match.get("amount"), match.get("unit"))
        annotated.append({**ing, "in_stock": match is not None, "have": have})
    return annotated


@app.route('/api/recipes/<name>', methods=['GET'])
@require_token
def api_recipe_detail(name):
    """Return full recipe details as JSON."""
    from lib.cooking_windows import recipe_duration
    recipes_dir = _resolve_recipes_dir()
    filepath = (recipes_dir / f"{name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()):
        return jsonify({"error": "Invalid recipe name"}), 400

    if not filepath.exists():
        return jsonify({"error": f"Recipe not found: {name}"}), 404

    try:
        content = filepath.read_text(encoding='utf-8')
        parsed = parse_recipe_file(content)
        fm = parsed['frontmatter']
        body_data = parse_recipe_body(parsed['body'])

        nutrition = None
        if fm.get('nutrition_calories') is not None:
            nutrition = {
                "calories": fm.get('nutrition_calories'),
                "protein": fm.get('nutrition_protein'),
                "carbs": fm.get('nutrition_carbs'),
                "fat": fm.get('nutrition_fat'),
                "coverage": fm.get('nutrition_coverage'),
                "confidence": fm.get('nutrition_confidence'),
                "source": fm.get('nutrition_source'),
            }

        image_file = recipes_dir / "Images" / f"{name}.jpg"
        image = f"{name}.jpg" if image_file.exists() else None

        ingredients = _annotate_stock(body_data.get('ingredients', []))
        pairs_with = pairings.read(fm)

        return jsonify({
            "title": fm.get('title', name),
            "cuisine": fm.get('cuisine'),
            "protein": fm.get('protein'),
            "dish_type": fm.get('dish_type'),
            "difficulty": fm.get('difficulty'),
            "servings": fm.get('servings'),
            "cooking_duration": recipe_duration(fm),
            "prep_time": fm.get('prep_time'),
            "cook_time": fm.get('cook_time'),
            "total_time": fm.get('total_time'),
            "dietary": fm.get('dietary', []),
            "equipment": fm.get('equipment', []),
            "meal_occasion": fm.get('meal_occasion', []),
            "nutrition_calories": fm.get('nutrition_calories'),
            "nutrition_protein": fm.get('nutrition_protein'),
            "nutrition_carbs": fm.get('nutrition_carbs'),
            "nutrition_fat": fm.get('nutrition_fat'),
            "nutrition": nutrition,
            "image": image,
            "seasonal_ingredients": fm.get('seasonal_ingredients', []),
            "peak_months": fm.get('peak_months', []),
            "pairs_with": pairs_with,
            "pairs_with_missing": pairings.missing(pairs_with, recipes_dir),
            "source_url": fm.get('source_url'),
            "needs_review": fm.get('needs_review', False),
            "description": body_data.get('description', ''),
            "ingredients": ingredients,
            "instructions": body_data.get('instructions', []),
            "video_tips": body_data.get('video_tips', []),
            "body_markdown": parsed['body'],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/recipes/<name>/pairings', methods=['POST'])
@require_token
def api_set_pairings(name):
    """Replace the recipes this one pairs with. Body ``{"pairs_with": [names]}``;
    ``[]`` clears. Every name must be a recipe in the library, or nothing is written."""
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Body must be {\"pairs_with\": [recipe names]}"}), 400
    try:
        filepath = contained_markdown(_resolve_recipes_dir(), f"{name}.md")
    except ValueError:
        return jsonify({"error": "Invalid recipe name"}), 400
    if not filepath.exists():
        return jsonify({"error": f"Recipe not found: {name}"}), 404
    try:
        stored = pairings.set_pairings(filepath, data.get("pairs_with"))
    except pairings.PairingError as exc:
        return jsonify({"error": str(exc)}), 400
    _recipe_cache["data"] = None
    _recipe_ingredient_cache["data"] = None
    return jsonify({"recipe": name, "pairs_with": stored})


@app.route('/recipe/<name>', methods=['GET'])
def recipe_detail_page(name):
    """Serve the interactive recipe detail page with live ingredient scaling."""
    if _browser_view_config()["state"] == "expired":
        return _serve_page('recipe_detail.html'), 200, {'Content-Type': 'text/html'}
    recipes_dir = _resolve_recipes_dir()
    filepath = (recipes_dir / f"{name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()) or not filepath.exists():
        # error_page() escapes the reflected name itself now; escaping here
        # too would double-escape (the f-string demotes Markup to plain str,
        # so the outer escape would re-escape the entities).
        return error_page(f"Recipe not found: {name}"), 404

    # This escape hatch must work before (or without) the gated JSON request.
    # Build it from the validated filename, not the recipe's display title.
    obsidian_url = (f"obsidian://open?vault={quote(paths.vault_root().name, safe='')}"
                    f"&file={quote('Recipes/' + name, safe='')}")
    html = _serve_page('recipe_detail.html', [
        ('<!--OBSIDIAN_URL-->', str(escape(obsidian_url))),
    ])
    return html, 200, {'Content-Type': 'text/html'}


def _window_start_or_error(raw_start, *, json_errors=False):
    """Parse a window request's ``?start=``; ``?week=`` beside it is an error.

    Returns ``(start, None)``, or ``(None, response)`` where the response is a
    400 (a JSON ``{"error": ...}`` body when ``json_errors``, else an error page).
    """
    from lib import window_view

    def fail(message):
        if json_errors:
            return None, (jsonify({'error': message}), 400)
        return None, (error_page(message), 400)

    if request.args.get('week'):
        return fail("Use either ?week= or ?start=, not both.")
    try:
        return window_view.parse_start(raw_start), None
    except ValueError:
        return fail("Invalid start (expected YYYY-MM-DD or 'today')")


@app.route('/plan-week', methods=['GET'])
def plan_week_page():
    """The Sunday-planning command center: one page, three steps (fill →
    review → print). Defaults to next week; ?week= overrides.
    """
    from lib import plan_week, print_week

    base = web_origin()
    raw_week = request.args.get('week')
    raw_start = request.args.get('start')

    if raw_start is not None:
        start, bad = _window_start_or_error(raw_start)
        if bad:
            return bad
        try:
            packet = print_week.build_window_packet(
                start, paths.vault_root(), _resolve_recipes_dir(),
                include_recipes=False)
            targets = packet["targets"]
        except FileNotFoundError:
            packet = None
            from lib.print_week import _targets_dict
            targets, _ = _targets_dict(paths.vault_root())
        label = print_week.format_window_label(print_week.window_dates(start))
        iso = start.isocalendar()
        week = f"{iso[0]}-W{iso[1]:02d}"
        body = plan_week.render_plan_center_html(
            week, packet, targets, base, '', '',
            nav=plan_week.window_nav_html(start, base, label),
            print_href=f"/print/week?start={start.isoformat()}", dated_rows=True)
        html = _serve_page('plan_week.html', [('<!--CENTER-->', body)])
        return html, 200, {'Content-Type': 'text/html'}

    week = raw_week
    if not week:
        week = plan_week.default_week()
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return error_page(f"Invalid week format: {week} (expected YYYY-WNN)"), 400

    try:
        packet = print_week.build_week_packet(
            week, paths.vault_root(), _resolve_recipes_dir())
        targets = packet["targets"]
    except FileNotFoundError:
        packet = None
        from lib.print_week import _targets_dict
        targets, _ = _targets_dict(paths.vault_root())

    body = plan_week.render_plan_center_html(
        week, packet, targets, base,
        plan_week.shift_week(week, -1), plan_week.shift_week(week, 1),
        window_link=True)
    html = _serve_page('plan_week.html', [('<!--CENTER-->', body)])
    return html, 200, {'Content-Type': 'text/html'}


def _print_window_start():
    """The rolling print window's first day: ?start=YYYY-MM-DD|today, else today.

    Raises ValueError on a malformed start, or one whose seven-day window runs
    past the last representable date (see lib.window_view.parse_start).
    """
    from lib.window_view import parse_start
    return parse_start(request.args.get('start'))


@app.route('/print/week', methods=['GET'])
def print_week_page():
    """Printable one-page 'week packet': plan grid + macros vs targets +
    shopping list + do-ahead prep.

    By default it covers today and the six days after it (?start= moves the
    first day), so a packet printed mid-week is all future. ?week=YYYY-WNN
    prints that ISO week instead (the /plan-week print button). ?tasks=1
    regenerates prep (an LLM call) instead of read-only cache; every planned
    recipe prints in full (one page each) unless ?recipes=0.
    """
    from lib import print_week

    week = request.args.get('week')
    include_tasks = request.args.get('tasks') in ('1', 'true', 'yes')
    include_recipes = request.args.get('recipes') not in ('0', 'false', 'no')
    if week:
        if not re.match(r'^\d{4}-W\d{2}$', week):
            return error_page(f"Invalid week format: {week} (expected YYYY-WNN)"), 400
        try:
            packet = print_week.build_week_packet(
                week, paths.vault_root(), _resolve_recipes_dir(),
                include_tasks=include_tasks, include_recipes=include_recipes)
        except FileNotFoundError:
            return error_page(f"No meal plan for {week} yet — plan a week first."), 404
    else:
        try:
            start = _print_window_start()
        except ValueError:
            return error_page("Invalid start date (expected YYYY-MM-DD)"), 400
        try:
            packet = print_week.build_window_packet(
                start, paths.vault_root(), _resolve_recipes_dir(),
                include_tasks=include_tasks, include_recipes=include_recipes)
        except FileNotFoundError as exc:
            return error_page(f"{exc} — plan a week first."), 404

    base = web_origin()
    body = print_week.render_packet_html(packet, base_url=base)
    html = _serve_page('print_week.html', [('<!--PACKET-->', body)])
    return html, 200, {'Content-Type': 'text/html'}


@app.route('/api/window', methods=['GET'])
@require_token
def api_window():
    """The rolling window as JSON: seven days from ?start= (YYYY-MM-DD|today),
    default today. Read-only; every window page and tool reads this payload."""
    from lib import window_view
    start, bad = _window_start_or_error(request.args.get('start'), json_errors=True)
    if bad:
        return bad
    return jsonify(window_view.window_payload(
        start, paths.vault_root(), _resolve_recipes_dir()))


@app.route('/api/day-macros', methods=['GET'])
@require_token
def api_day_macros():
    """Each day's calories, protein, carbs and fat against the whole-day targets,
    from the one source (lib/day_summary.for_dates). ?start=YYYY-MM-DD|today gives
    seven days from that date (default today); ?week=YYYY-Www gives that week,
    Monday first. Both, or a bad value, is a 400. Read-only; never calls a model."""
    from lib import day_summary
    week = request.args.get('week')
    if week is not None:
        if request.args.get('start') is not None:
            return jsonify({'error': 'Use either ?week= or ?start=, not both.'}), 400
        try:
            dates = day_summary.week_dates(week)
        except ValueError:
            return jsonify({'error': 'Invalid week (expected YYYY-Www)'}), 400
    else:
        start, bad = _window_start_or_error(request.args.get('start'), json_errors=True)
        if bad:
            return bad
        dates = [start + timedelta(days=i) for i in range(7)]
    result = day_summary.for_dates(dates, paths.vault_root(), _resolve_recipes_dir())
    return jsonify({**result, 'dates': [d.isoformat() for d in dates]})


def _packet_response(packet):
    """Expose recorded freshness only; source freshness has not been checked."""
    return {**packet, "freshness": {
        **{key: packet.get(key) for key in (
            "generated_at", "updated_at", "store_refreshed_at", "reviewed_at", "revision", "status")},
        "source_changes_checked": False,
    }}


def _packet_error(fn):
    """Keep untrusted payloads and internal exceptions out of client errors."""
    @functools.wraps(fn)
    def wrapper(week, *args, **kwargs):
        from lib import cooking_packet_jobs as jobs, cooking_packet_store as store
        try:
            parse_iso_week(week)
            return fn(week, *args, **kwargs)
        except store.RevisionConflict:
            current = store.get_packet(week)
            return jsonify({"error": "Packet changed. Load the latest revision and retry.",
                            "revision": current["revision"] if current else None}), 409
        except jobs.OperationConflict:
            return jsonify({"error": "A refresh for this week is already running."}), 409
        except jobs.OperationCapacity:
            return jsonify({"error": "Refresh workers are busy. Please retry shortly."}), 503
        except KeyError:
            return jsonify({"error": "No saved cooking packet for this week."}), 404
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid cooking packet request."}), 400
        except sqlite3.OperationalError:
            return jsonify({"error": "Packet storage is busy. Please retry."}), 503
        except Exception:
            return jsonify({"error": "Could not load or save the cooking packet."}), 500
    return wrapper


@app.route('/api/cooking-packets/<week>', methods=['GET'])
@require_token
@_packet_error
def api_cooking_packet_get(week):
    from lib import cooking_packet_store as store
    packet = store.get_packet(week)
    if packet is None:
        raise KeyError(week)
    return jsonify(_packet_response(packet))


@app.route('/api/cooking-packets/<week>', methods=['PATCH'])
@require_token
@_packet_error
def api_cooking_packet_patch(week):
    from lib import cooking_packet_store as store
    if not request.is_json:
        return jsonify({"error": "Content-Type must be application/json."}), 415
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or not {"revision", "changes"} <= set(data)
            or set(data) - {"revision", "changes", "status"}
            or ("status" in data and data["status"] not in ("draft", "reviewed"))):
        raise ValueError('invalid packet patch')
    packet = store.patch_packet(week, data["revision"], data["changes"], status=data.get("status"))
    return jsonify(_packet_response(packet))


@app.route('/api/cooking-packets/<week>/refresh', methods=['POST'])
@require_token
@_packet_error
def api_cooking_packet_refresh(week):
    from lib import cooking_packet_jobs as jobs, cooking_packet_store as store
    from lib import cooking_packet_builder, recipe_phases
    if not request.is_json:
        return jsonify({"error": "Content-Type must be application/json."}), 415
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"request_id"}:
        raise ValueError('invalid refresh request')
    request_id = data["request_id"]

    def refresh():
        with recipe_phases.classification_refresh():
            draft = cooking_packet_builder.build_week_draft(week, paths.recipes_dir())
        saved = store.replace_generated(week, draft, request_id=request_id)
        return {"revision": saved["revision"]}

    return jsonify(jobs.start_operation('packet', week, request_id, refresh)), 202


@app.route('/api/cooking-packets/<week>/refresh/<operation_id>', methods=['GET'])
@require_token
@_packet_error
def api_cooking_packet_refresh_status(week, operation_id):
    from lib import cooking_packet_jobs as jobs
    operation = jobs.get_operation('packet', week, operation_id)
    if operation is None:
        return jsonify({"error": "Refresh operation not found. Retry the refresh."}), 404
    return jsonify(operation)


def _packet_page_week():
    """The ?week= a packet page was asked for; the current ISO week when none was.

    No week means "this week" — the Home page links to the bare path. Two
    ``week`` params is still a client bug and stays an error.
    """
    weeks = request.args.getlist('week')
    if not weeks:
        from lib.plan_week import current_week
        return current_week()
    if len(weeks) != 1:
        raise ValueError('one week required')
    return parse_iso_week(weeks[0])


@app.route('/cooking-packet', methods=['GET'])
def cooking_packet_page():
    """Render only the mobile shell; the explicit refresh API assembles data."""
    try:
        week = _packet_page_week()
    except ValueError:
        return error_page('Choose a valid week (YYYY-Www) to open a cooking packet.'), 400
    return render_template('cooking_packet.html', week=week)


@app.route('/print/cooking-packet', methods=['GET'])
def print_cooking_packet_page():
    """Print a saved snapshot only; never build, classify, or look up products."""
    from lib import cooking_packet_store as store
    from lib.cooking_packet_render import render_print_packet
    try:
        week = _packet_page_week()
    except ValueError:
        return error_page('Choose a valid week (YYYY-Www) to print a cooking packet.'), 400
    packet = store.get_packet(week)
    if packet is None:
        return _html_page('Cooking packet',
            '<p>No cooking packet has been saved for this week.</p>'
            f'<p><a href="/cooking-packet?week={escape(week)}">Build cooking packet</a></p>'), 404
    return render_template('print_cooking_packet.html', week=week,
                           packet_html=render_print_packet(packet))


@app.route('/recipe-card/<name>', methods=['GET'])
def recipe_card_page(name):
    """Serve a printable 'grid' (Cooking-for-Engineers matrix) recipe card.

    The step grouping is AI-inferred (cached in a <recipe>.grid.json sidecar);
    ?force=1 recomputes it. The recipe's own extracted steps are never altered.
    """
    from html import escape as _escape
    from lib import recipe_grid, serving_ledger
    from lib.recipe_parser import parse_recipe_file, parse_recipe_body

    if _browser_view_config()["state"] == "expired":
        return _serve_page('recipe_detail.html'), 200, {'Content-Type': 'text/html'}
    recipes_dir = _resolve_recipes_dir()
    filepath = (recipes_dir / f"{name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()) or not filepath.exists():
        return error_page(f"Recipe not found: {name}"), 404

    force = request.args.get('force') in ('1', 'true', 'yes')
    parsed = parse_recipe_file(filepath.read_text(encoding="utf-8"))
    fm = parsed["frontmatter"]
    ingredients = parse_recipe_body(parsed["body"]).get("ingredients", [])

    spec = recipe_grid.build_grid(name, recipes_dir, force=force)
    grid_html = recipe_grid.render_grid_html(spec, ingredients)

    title = _escape(str(fm.get("title") or name))
    meta_parts = []
    servings = fm.get("servings")
    if servings:
        meta_parts.append(f"Serves <strong>{_escape(str(servings))}</strong>")
    macros = serving_ledger.recipe_macros(name, recipes_dir)
    if macros:
        meta_parts.append(
            f"<strong>{macros['protein']} g</strong> protein · "
            f"<strong>{macros['calories']}</strong> kcal per serving")
    meta = " &nbsp;·&nbsp; ".join(meta_parts) or "—"

    review = ""
    if spec.get("needs_review"):
        src = _escape(str(spec.get("source", "AI")))
        review = ("<div class='review-note'>⚠️ The step grouping below is "
                  f"AI-suggested ({src}) — sanity-check it against the recipe. "
                  "Your recipe's own steps are unchanged.</div>")

    html = _serve_page('recipe_card.html', [
        ('__CARD_TITLE__', title),
        ('__CARD_META__', meta),
        ('__REVIEW_NOTE__', review),
        ('<!--GRID-->', grid_html),
    ])
    return html, 200, {'Content-Type': 'text/html'}


# ---- Print → PDF --------------------------------------------------------------
# Every print button opens one of these instead of calling window.print(), so
# printing works the same from the iPad, the phone and the Mac: the device's PDF
# viewer always has Print. Each route validates its input and checks the page
# has something to print *before* launching Chromium, then renders the real
# print page over loopback (lib/print_pdf.py) so one stylesheet stays the
# authority for both preview and paper. Only the page's own options pass
# through to the loopback URL.

def _pdf_disposition(filename: str) -> str:
    ascii_name = re.sub(r'[^A-Za-z0-9 ._,()-]+', '', filename).strip() or 'KitchenOS.pdf'
    return f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'


def _print_pdf_response(page_path: str, params: dict, filename: str):
    from urllib.parse import urlencode
    from flask import Response
    from lib import print_pdf

    port = request.environ.get('SERVER_PORT') or os.getenv('PORT', '5000')
    query = urlencode({k: v for k, v in params.items() if v})
    url = f"http://127.0.0.1:{port}{page_path}" + (f"?{query}" if query else "")
    try:
        data = print_pdf.render_pdf(url)
    except print_pdf.PdfSourceError as exc:
        status = exc.status if 400 <= exc.status < 600 else 502
        return error_page("The print page couldn't be built, so there's no PDF to open."), status
    except print_pdf.PdfError as exc:
        app.logger.warning("PDF render failed for %s: %s", page_path, exc)
        return error_page("Couldn't build the PDF right now. Try again in a moment."), 503
    response = Response(data, mimetype='application/pdf')
    response.headers['Content-Disposition'] = _pdf_disposition(filename)
    response.headers['Cache-Control'] = 'no-store'
    return response


def _truthy_arg(name):
    return '1' if request.args.get(name) in ('1', 'true', 'yes') else None


@app.route('/print/week.pdf', methods=['GET'])
def print_week_pdf():
    recipes = '0' if request.args.get('recipes') in ('0', 'false', 'no') else None
    week = request.args.get('week')
    if not week:
        # Pin the start so the second (render) request prints the same days
        # even if it lands after midnight.
        from lib.print_week import format_window_label, window_dates
        try:
            start = _print_window_start()
        except ValueError:
            return error_page("Invalid start date (expected YYYY-MM-DD)"), 400
        return _print_pdf_response(
            '/print/week',
            {'start': start.isoformat(), 'recipes': recipes, 'tasks': _truthy_arg('tasks')},
            f"KitchenOS {format_window_label(window_dates(start))}.pdf")
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return error_page(f"Invalid week format: {week} (expected YYYY-WNN)"), 400
    if not (paths.vault_root() / "Meal Plans" / f"{week}.md").exists():
        return error_page("No meal plan for that week yet — plan a week first."), 404
    return _print_pdf_response(
        '/print/week',
        {'week': week, 'recipes': recipes, 'tasks': _truthy_arg('tasks')},
        f"KitchenOS week {format_week_range(week)}.pdf")


@app.route('/print/cooking-packet.pdf', methods=['GET'])
def print_cooking_packet_pdf():
    from lib import cooking_packet_store as store
    try:
        week = _packet_page_week()
    except ValueError:
        return error_page('Choose a valid week (YYYY-Www) to print a cooking packet.'), 400
    if store.get_packet(week) is None:
        return error_page('No cooking packet has been saved for this week.'), 404
    return _print_pdf_response(
        '/print/cooking-packet', {'week': week},
        f"Cooking packet {format_week_range(week)}.pdf")


@app.route('/recipe-card/<name>.pdf', methods=['GET'])
def recipe_card_pdf(name):
    try:
        path = contained_markdown(_resolve_recipes_dir(), name + '.md')
    except ValueError:
        return error_page(f"Recipe not found: {name}"), 404
    if not path.is_file():
        return error_page(f"Recipe not found: {name}"), 404
    return _print_pdf_response(
        '/recipe-card/' + quote(name, safe=''), {}, f"{name}.pdf")


@app.route('/images/<path:filename>', methods=['GET'])
def serve_recipe_image(filename):
    """Serve recipe images from Obsidian vault."""
    # Block path traversal
    if '..' in filename or '/' in filename:
        return '', 404

    image_path = OBSIDIAN_RECIPES_PATH / "Images" / filename
    if not image_path.exists():
        return '', 404

    return send_file(image_path, mimetype='image/jpeg')


def _clear_import_failure(url):
    """The link is in the library now, so it is no longer a failed import."""
    try:
        from lib import dead_letter
        dead_letter.clear_url(paths.dead_letter_path(), url)
    except Exception:
        pass


@app.route('/extract', methods=['POST'])
def extract_recipe():
    """Run full recipe extraction and save to Obsidian."""
    data = request.get_json(force=True, silent=True) or {}
    url = data.get('url')

    if not url:
        return jsonify({'error': 'No URL provided'}), 400
    parts = urlsplit(url.strip()) if isinstance(url, str) else None
    if parts is None or parts.scheme not in ('http', 'https') or not parts.netloc:
        msg = 'URL must start with http:// or https://'
        return jsonify({'status': 'error', 'error': msg, 'message': msg}), 400
    url = url.strip()

    try:
        result = subprocess.run(
            ['.venv/bin/python', 'extract_recipe.py', url],
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parent),
            timeout=300  # 5 min timeout
        )

        # Parse output for "SAVED: /path/to/file.md"
        if result.returncode == 0 and 'SAVED:' in result.stdout:
            saved_line = [l for l in result.stdout.split('\n') if 'SAVED:' in l][0]
            filepath = saved_line.split('SAVED:')[1].strip()
            recipe_name = Path(filepath).stem
            _clear_import_failure(url)
            return jsonify({'status': 'success', 'recipe': recipe_name})
        # A duplicate is not a failure: the script exits 0 and says so on stdout.
        exists = re.search(r'Recipe already exists:\s*(.+)', result.stdout or '')
        if result.returncode == 0 and exists:
            existing = exists.group(1).strip()
            _clear_import_failure(url)
            return jsonify({'status': 'exists', 'recipe': Path(existing).stem})

        # Real failure: keep its real reason. stderr first, then the last thing
        # the script said, and only then the generic words.
        stdout_lines = [l.strip() for l in (result.stdout or '').splitlines() if l.strip()]
        error_msg = ((result.stderr or '').strip()
                     or (stdout_lines[-1] if stdout_lines else '')
                     or 'Extraction failed')
        return jsonify({'status': 'error', 'message': error_msg}), 500

    except subprocess.TimeoutExpired:
        return jsonify({'status': 'error', 'message': 'Extraction timed out (5 min)'}), 504
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@app.route('/generate-shopping-list', methods=['POST'])
def generate_shopping_list_endpoint():
    """Generate shopping list markdown split by current inventory matches.

    **Annotates, never decrements.** This is the one-shot trigger — the button on
    `/current/shopping-list`, the only one reachable from the phone you shop with
    — so there's no confirmation step to approve inventory writes against. It
    reads the pantry to keep every inventory match out of the Reminders-bound
    checklist and records those matches under "Inventory matches — verify";
    the preview/confirm pair
    (`/api/shopping-list/preview` → `/confirm`) remains the only path that
    actually decrements stock.

    Until now this passed no pantry at all, so the list you generated from your
    phone told you to buy the garlic salt, eggs and brown sugar already in the
    kitchen. Pass `use_pantry: false` to get the old raw-demand behaviour.
    """
    data = request.get_json(force=True, silent=True) or {}
    week = data.get('week')

    if not week:
        return jsonify({'success': False, 'error': 'No week provided'}), 400

    try:
        # The field carries a list key: "rolling" or an ISO week.
        week = ROLLING if week == ROLLING else parse_iso_week(week)
        filepath = shopping_list_path(SHOPPING_LISTS_PATH, week)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    use_pantry = data.get('use_pantry', True)

    from lib.apple_integration.models import RevisionConflict
    try:
        result, document = _rebuild_shopping_list(week, use_pantry=use_pantry)
    except RevisionConflict as exc:
        return jsonify({'success': False, 'error': str(exc)}), 409
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    if document is None:
        return jsonify(result), 400
    lines = result.get('lines') or []
    inventory_matches = result.get('inventory_matches', []) if use_pantry else []
    filename = filepath.name
    all_items = document.rows
    generated_purchase_items = [row for row in document.rows if row.kind == 'gen']
    # Fallback rows (below-par staples) are manual rows the generator wrote;
    # manual_count stays "your own additions" and they are counted apart.
    fallback_items = [row for row in document.rows if row.tag == 'fallback']
    manual_items = [row for row in document.rows if row.kind == 'manual' and row.tag != 'fallback']

    living = {}
    if week == ROLLING:
        from lib.living_list import living_meta
        living = {k: v for k, v in _living_window_fields(
            living_meta(document)['window_start']).items() if k != 'stale'}

    return jsonify({
        **living,
        'success': True,
        'file': f"Shopping Lists/{filename}",
        'item_count': len(all_items),
        'generated_count': len(generated_purchase_items),
        'manual_count': len(manual_items),
        'fallback_count': len(fallback_items),
        'inventory_match_count': len(inventory_matches),
        'inventory_credited_count': sum(
            1 for line in lines if line.get('status') == 'credited'),
        'inventory_review_count': sum(
            1 for line in lines if line.get('status') == 'review'),
        'recipes': result['recipes'],
        'warnings': result.get('warnings', [])
    })


@app.route('/send-to-reminders', methods=['POST'])
@require_token
def send_to_reminders_endpoint():
    """Send this week's unchecked shopping-list items to Apple Reminders.

    Reachable from the phone since the shopping-list page's Send to Reminders
    button became plain HTTP; its Obsidian ``kitchenos://`` original is handled by
    a macOS helper app that no longer exists.
    """
    from lib.reminders import add_to_reminders

    data = request.get_json(force=True, silent=True) or {}
    week = data.get('week')

    if not week:
        return jsonify({'success': False, 'error': 'No week provided'}), 400

    if week == ROLLING:
        return jsonify({'success': False, 'error': (
            "The next-7-days list can't be sent to Reminders yet; "
            "a later release adds it.")}), 400

    try:
        week = parse_iso_week(week)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    from lib.apple_integration import service as apple_service
    try:
        queued = apple_service.enqueue('shopping', week)
    except apple_service.DestinationRequired as exc:
        # A question for the user, not a failure: say which lists they can pick.
        return jsonify(success=False, needs_list=True, error=str(exc),
                       lists=exc.lists, queued=0, delivered=0)
    except (apple_service.RevisionConflict, apple_service.SourceUnavailable) as exc:
        return jsonify(success=False, error=str(exc), queued=0, delivered=0), 409
    if queued is not None:
        target = f" for {queued['list']}" if queued['list'] else ""
        return jsonify({**queued, 'message': (
            f"Queued {queued['queued']} change(s){target}; the Mac app delivers them"
            if queued['queued'] else "Reminders is up to date")})

    # Parse shopping list
    result = parse_shopping_list_file(week)

    if not result['success']:
        return jsonify(result), 400

    if not result['items']:
        return jsonify({
            'success': True,
            'items_sent': 0,
            'queued': 0, 'delivered': 0,
            'items_skipped': result['skipped'],
            'message': 'No unchecked items to send'
        })

    # Send to Reminders. add_to_reminders creates the list if it's missing, so a
    # separate create call would just be another ~0.4s round-trip.
    try:
        sent = add_to_reminders(result['items'], "Shopping")

        return jsonify({
            'success': True,
            'items_sent': sent,
            'queued': 0, 'delivered': sent,
            'items_skipped': result['skipped']
        })
    except Exception as e:
        return jsonify({
            'success': False,
            'error': f'Failed to add to Reminders: {e}'
        }), 500


@app.route('/calendar.ics', methods=['GET'])
def serve_calendar():
    """Serve the meal plan calendar ICS file."""
    ics_path = paths.calendar_ics_path()

    if not ics_path.exists():
        return "Calendar not generated. Run sync_calendar.py first.", 404

    return send_file(
        ics_path,
        mimetype='text/calendar',
        as_attachment=False,
        download_name='meal_calendar.ics'
    )


@app.route('/refresh-nutrition', methods=['GET'])
def refresh_nutrition():
    """Regenerate nutrition dashboard for a given week."""
    from lib.nutrition_dashboard import save_dashboard

    week = request.args.get('week')

    if not week:
        return error_page("Error: week parameter required (e.g., 2026-W03)"), 400

    vault_path = paths.vault_root()

    try:
        output_path, warnings = save_dashboard(week, vault_path)

        # Generate success page with link to dashboard
        warnings_html = ""
        if warnings:
            warnings_list = "".join(f"<li>{w}</li>" for w in warnings)
            warnings_html = (
                f'<div class="card warn" style="margin-top:1rem;">'
                f'<strong>Warnings:</strong><ul>{warnings_list}</ul></div>'
            )

        return _html_page("KitchenOS", f'''
<div class="card ok"><strong>Success</strong><br>Dashboard updated for {_week_label(week)}</div>
{warnings_html}
<p><a href="obsidian://open?vault={VAULT_NAME}&file=Nutrition%20Dashboard">View Dashboard</a></p>
''')

    except FileNotFoundError as e:
        return error_page(f"Error: {str(e)}"), 404
    except ValueError as e:
        return error_page(f"Error: {str(e)}"), 400
    except Exception as e:
        return error_page(f"Error generating dashboard: {str(e)}"), 500


@app.route('/refresh', methods=['GET'])
def refresh_template():
    """Regenerate recipe file with current template, preserving data and notes."""
    filename = request.args.get('file')

    if not filename:
        return error_page("Error: file parameter required"), 400

    try:
        filepath = contained_markdown(OBSIDIAN_RECIPES_PATH, filename)
    except ValueError as exc:
        return error_page(f"Error: {exc}"), 400
    filename = filepath.name

    if not filepath.exists():
        return error_page(f"Error: Recipe not found: {filename}"), 404

    try:
        # Read and parse existing file
        content = filepath.read_text(encoding='utf-8')
        parsed = parse_recipe_file(content)
        frontmatter = parsed['frontmatter']
        body = parsed['body']

        # Extract notes to preserve
        my_notes = extract_my_notes(content)

        # Parse body for recipe data
        body_data = parse_recipe_body(body)

        # Build recipe_data from frontmatter + body.
        #
        # This dict used to be spelled out here and had fallen behind the
        # schema — 18 keys where the template renders 30 — so a "Refresh
        # template" press silently returned banner, all four macros,
        # serving_size, meal_occasion, seasonal_ingredients and peak_months as
        # null. lib/recipe_refresh owns the mapping now so it stays in one
        # place; see that module for why the merge below is schema-driven.
        recipe_data = recipe_refresh.template_payload(frontmatter, body_data)

        # Create backup
        create_backup(filepath)

        # Regenerate markdown (preserve original date_added)
        new_content = format_recipe_markdown(
            recipe_data,
            video_url=frontmatter.get('source_url', ''),
            video_title=frontmatter.get('video_title', ''),
            channel=frontmatter.get('source_channel', ''),
            date_added=frontmatter.get('date_added')
        )

        # The template has no slot for keys other producers write — short_title,
        # the fit_* family, nutrition_coverage, cook_count, last_cooked — so a
        # re-render drops them outright. Put back anything declared that the
        # render lost.
        new_content = recipe_refresh.preserve_unrendered(new_content, frontmatter)

        # Inject preserved notes
        if my_notes and my_notes != "<!-- Your personal notes, ratings, and modifications go here -->":
            new_content = inject_my_notes(new_content, my_notes)

        # Write file
        filepath.write_text(new_content, encoding='utf-8')

        return success_page("Template refreshed successfully", filename)

    except Exception as e:
        return error_page(f"Error refreshing template: {str(e)}"), 500


@app.route('/reprocess', methods=['GET'])
def reprocess_recipe():
    """Full re-extraction: fetch from YouTube, run through Ollama, regenerate."""
    filename = request.args.get('file')

    if not filename:
        return error_page("Error: file parameter required"), 400

    try:
        filepath = contained_markdown(OBSIDIAN_RECIPES_PATH, filename)
    except ValueError as exc:
        return error_page(f"Error: {exc}"), 400
    filename = filepath.name

    if not filepath.exists():
        return error_page(f"Error: Recipe not found: {filename}"), 404

    try:
        # Read existing file to get source_url and notes
        content = filepath.read_text(encoding='utf-8')
        parsed = parse_recipe_file(content)
        frontmatter = parsed['frontmatter']

        source_url = frontmatter.get('source_url')
        if not source_url:
            return error_page("Error: Cannot reprocess - no source URL in recipe"), 400

        # Extract notes to preserve
        my_notes = extract_my_notes(content)

        # Create backup before re-extraction
        create_backup(filepath)

        # Run full extraction
        result = subprocess.run(
            ['.venv/bin/python', 'extract_recipe.py', source_url],
            capture_output=True,
            text=True,
            # Resolve from this file, never a literal. This was hardcoded to
            # ~/GitHub/KitchenOS, a path that stopped existing at the macOS 27
            # rebuild, so every press of the "Re-extract" button baked into all
            # 252 recipe notes raised FileNotFoundError into the generic
            # handler below and rendered an error page. /extract (above) had
            # already been fixed; these two drifted apart.
            cwd=str(Path(__file__).resolve().parent),
            timeout=300
        )

        if result.returncode != 0:
            error_msg = result.stderr.strip() if result.stderr else 'Extraction failed'
            return error_page(f"Error: {error_msg}"), 500

        # Inject preserved notes into the newly created file
        if my_notes and my_notes != "<!-- Your personal notes, ratings, and modifications go here -->":
            # Re-read the file (extract_recipe.py may have written to different filename)
            if filepath.exists():
                new_content = filepath.read_text(encoding='utf-8')
                new_content = inject_my_notes(new_content, my_notes)
                filepath.write_text(new_content, encoding='utf-8')

        return success_page("Recipe re-extracted successfully", filename)

    except subprocess.TimeoutExpired:
        return error_page("Error: Extraction timed out (5 min)"), 504
    except Exception as e:
        return error_page(f"Error: {str(e)}"), 500


@app.route('/api/meal-plan/<week>', methods=['GET'])
@require_token
def api_meal_plan_get(week):
    """Return meal plan as structured JSON."""
    match = re.match(r'^(\d{4})-W(\d{2})$', week)
    if not match:
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400

    year = int(match.group(1))
    week_num = int(match.group(2))

    plan_file = MEAL_PLANS_PATH / f"{week}.md"

    if plan_file.exists():
        content = plan_file.read_text(encoding="utf-8")
    else:
        # Reading a week must not create it. This used to write the file (and
        # regenerate the index) for any week it was asked about, and the
        # planner's prev/next nav calls it once per click with no bounds — so
        # idly paging through the calendar minted plan files. `2026-W52`,
        # `2027-W01` and `2030-W20` in the real vault are its output, not test
        # residue, and `sync_calendar.py` globs every plan file, so they shipped
        # to the subscribed calendar every morning at 06:05.
        #
        # The empty skeleton is still returned so the planner renders a usable
        # week; the file appears on the first actual write (a cook, or the
        # 06:00 agent), which is where `regenerate_index` now happens too.
        content = generate_meal_plan_markdown(year, week_num)

    parsed = parse_meal_plan(content, year, week_num, all_entries=True)

    days = []
    planned_meals = []
    macro_cache: dict = {}

    def serialize_entry(entry):
        # One serializer keeps the legacy day fields and complete viewing list
        # consistent, including a plate's canonical member identities.
        slot_json = {"name": entry.name, "servings": entry.servings, "kind": entry.kind}
        if entry.kind == "meal":
            meal_def = meal_loader.load_meal(entry.name)
            if meal_def is not None:
                slot_json["sub_recipes"] = [
                    {"recipe": sub.recipe, "servings": sub.servings}
                    for sub in meal_def.sub_recipes
                ]
                # The planner loads its meal index concurrently, so include
                # the plate metadata here. Nutrition remains per 1x bundle.
                slot_json["slot"] = meal_def.slot
                slot_json["nutrition"] = meal_nutrition(
                    meal_def, OBSIDIAN_RECIPES_PATH, macro_cache=macro_cache)
        return slot_json

    for day_data in parsed:
        day_json = {
            "day": day_data["day"],
            "date": day_data["date"].isoformat(),
            "breakfast": None, "lunch": None, "snack": None, "dinner": None,
        }
        for meal in ("breakfast", "lunch", "snack", "dinner"):
            for entry in day_data[meal]:
                slot_json = serialize_entry(entry)
                if day_json[meal] is None:
                    day_json[meal] = slot_json
                planned_meals.append({"date": day_json["date"], "meal": meal, **slot_json})
        days.append(day_json)

    return jsonify({"week": week, "days": days, "planned_meals": planned_meals})


@app.route('/api/meal-plan/<week>', methods=['PUT'])
@require_token
def api_meal_plan_put(week):
    """Save meal plan from structured JSON."""
    match = re.match(r'^(\d{4})-W(\d{2})$', week)
    if not match:
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400

    # Fail closed at the legacy/board boundary: this payload carries no
    # scale/placement info and would clobber ledger-authored Markdown. ONE owner
    # per week: a week with any cook of its own OR any serving placed on its
    # dates (a leftover from another week's cook) belongs to the ledger, and its
    # file is a generated mirror. Letting a grid save write it turned the
    # leftover into a plain [[X]] line beside meals the ledger never saw — the
    # "mixed" week every ledger reader then got wrong.
    from lib import day_summary, serving_ledger
    if (serving_ledger.cooks_for_week(week) or serving_ledger.placements_for_week(week)
            or day_summary.has_own_cooks(week)):
        return jsonify({
            "error": "week is ledger-managed",
            "detail": ("This week has cooks or a placed leftover in the serving "
                       "ledger, so its plan is edited on the board (POST /api/cooks), "
                       "not by saving the grid. Reload the week."),
        }), 409

    data = request.get_json(force=True, silent=True)
    if not data or "days" not in data:
        return jsonify({"error": "Request body must include 'days' array"}), 400

    content = rebuild_meal_plan_markdown(week, data["days"])

    MEAL_PLANS_PATH.mkdir(parents=True, exist_ok=True)
    plan_file = MEAL_PLANS_PATH / f"{week}.md"
    plan_file.write_text(content, encoding="utf-8")

    _recipe_cache["data"] = None

    return jsonify({"status": "saved", "week": week})


# --- Serving ledger -----------------------------------------------------------

def _ledger_error(fn):
    """Map ledger exceptions to HTTP codes; regenerate affected week views."""
    from functools import wraps
    from lib.serving_ledger import OverplacementError

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except OverplacementError as e:
            return jsonify({"error": str(e)}), 409
        except sqlite3.OperationalError:
            return jsonify({"error": "ledger busy, retry"}), 503
        except (ValueError, TypeError) as e:
            return jsonify({"error": str(e)}), 400
        except Exception as e:
            # Residual failures surface as JSON 500s, not HTML tracebacks —
            # board-mode JS reads resp.json() on every path.
            print(f"Error in {fn.__name__}: {e}", file=sys.stderr)
            return jsonify({"error": f"internal error: {e}"}), 500
    return wrapper


def _iso_week_of(date_str):
    from datetime import date as _date
    y, w, _ = _date.fromisoformat(date_str).isocalendar()
    return f"{y}-W{w:02d}"


#: Seconds within which an identical POST /api/cooks is treated as a repeat of
#: the same tap rather than a second cook. Deliberately short — see
#: serving_ledger.find_recent_duplicate.
COOK_DEDUPE_WINDOW_S = 10.0

#: Weeks with a prep-task precompute in flight, so a burst of chip drags
#: doesn't start one thread per drag. Guarded by _PRECOMPUTE_LOCK.
_PRECOMPUTING: set = set()
_PRECOMPUTE_LOCK = threading.Lock()


def _precompute_tasks_async(week: str):
    """Rebuild the week's prep-task sidecar off the request thread.

    This is the half of the /prep fix that `task_extractor` cannot do for
    itself. Inside a Flask request `llm_gate` caps inference at 8 s, but
    classifying a real week takes Haiku ~9.5 s — so a page render can never
    produce a real answer, and (correctly) refuses to cache the heuristic one
    it does produce. /prep therefore paid the full budget on every single load.

    A plain thread is enough: Flask's request context is thread-local, so this
    runs *outside* one, which is exactly what `llm_gate.budget_s` keys on — the
    caller's own 60 s applies here, nobody is waiting, and the result persists.
    Daemon so it can never hold up a shutdown; failures are swallowed because a
    missing sidecar is a slow page, not a broken one.
    """
    from lib import task_extractor

    with _PRECOMPUTE_LOCK:
        if week in _PRECOMPUTING:
            return
        _PRECOMPUTING.add(week)

    def run():
        try:
            task_extractor.extract_tasks(week, force=True)
        except Exception:
            app.logger.exception("prep-task precompute failed for %s", week)
        finally:
            with _PRECOMPUTE_LOCK:
                _PRECOMPUTING.discard(week)

    threading.Thread(target=run, name=f"precompute-tasks-{week}", daemon=True).start()


def _rebuild_shopping_list(week: str, use_pantry: bool = True):
    """Regenerate and save the week's shopping note from its current plan.

    Returns ``(result, document)``. ``document`` is None when the plan yields no
    list (``result['success']`` is False). Raises RevisionConflict / ValueError
    from ``save_shopping_note`` unchanged so each caller decides what they mean.
    Manual rows and checked state survive: ``save_shopping_note`` merges by row id.
    """
    from lib.shopping_note import save_shopping_note

    from lib.par_staples import fallback_items as par_fallback_items

    if week == ROLLING:
        return _rebuild_living_list(use_pantry)
    pantry = pantry_module.load_pantry() if use_pantry else None
    result = generate_shopping_list(week, pantry=pantry)
    if not result['success']:
        return result, None
    lines = result.get('lines') or []
    inventory_matches = result.get('inventory_matches', []) if use_pantry else []
    # Below-par staples become manual rows tagged "fallback". Without a pantry
    # there is nothing to compare against, so existing fallback rows are kept.
    document = save_shopping_note(
        week, lines, inventory_matches,
        selected_items=None if lines else result.get('purchase_items', result['items']),
        fallback_items=par_fallback_items(pantry))
    return result, document


def _living_note_exists() -> bool:
    return shopping_list_path(paths.shopping_lists_dir(), ROLLING).is_file()


#: A note last built longer ago than this is not accounted day by day: its
#: remembered purchases are forgotten (``living_list.ALL_USED``).
_LIVING_DROP_MAX_DAYS = 30


def _living_gap_dates(old_start, day):
    """The days that left the window without ever being in a stored one.

    Every date from ``old_start + 7`` up to the day before ``day``: the
    stored record covers the old window, and only days after it need reading
    from the plan. None when the day did not roll (no stored start, or the
    same day); ``[]`` when there is no such day (or the clock went back);
    ``living_list.ALL_USED`` when the start is unparseable or more than
    _LIVING_DROP_MAX_DAYS back.
    """
    from datetime import date as _date, timedelta as _timedelta
    from lib.living_list import ALL_USED

    if old_start is None or old_start == day.isoformat():
        return None
    try:
        old = _date.fromisoformat(old_start)
    except (TypeError, ValueError):
        return ALL_USED
    gap = (day - old).days
    if gap > _LIVING_DROP_MAX_DAYS:
        return ALL_USED
    return [old + _timedelta(days=i) for i in range(7, max(gap, 7))]


def _living_gap_needs(day, today_cook_ids):
    """``(dropped_needs, dropped_for)`` for the rebuild at ``day``. Never raises.

    The stored record (read by the merge under the note lock) covers the old
    window; this covers the gap days after it (``_living_gap_dates``), read
    from today's plan: every ledger cook they count that is neither in the
    stored record nor counted today, and every markdown day with meals.
    ``dropped_for`` is the stored start these were computed for; the merge
    checks it again under the lock. ``{}`` when there are no gap days or
    nothing was planned on them; ``ALL_USED`` when the use cannot be computed
    (no stored record, a failed build, an exception): what was bought is
    forgotten. None when the day did not roll.
    """
    from lib.living_list import (ALL_USED, _sum_needs, record_from_contributions,
                                 stored_counted_cook_ids, stored_window_start)
    from lib import shopping_list_generator as generator

    try:
        old_start = stored_window_start()
    except Exception:
        app.logger.exception("living-list start unreadable; forgetting purchases")
        return ALL_USED, None
    try:
        dates = _living_gap_dates(old_start, day)
        if dates is None or dates is ALL_USED:
            return dates, old_start
        if not dates:
            return {}, old_start
        stored_ids = stored_counted_cook_ids()
        if stored_ids is None:
            return ALL_USED, old_start
        result = generator.generate_shopping_list_for_dates(dates, None, contributions=True)
        if not result.get('success'):
            if result.get('week_sources'):
                app.logger.warning("living-list gap use unknown: %s", result.get('error'))
                return ALL_USED, old_start
            return {}, old_start
        gap = record_from_contributions(result['contributions'])
        skip = set(stored_ids) | {str(i) for i in today_cook_ids}
        return _sum_needs([n for k, n in gap['cooks'].items() if k not in skip]
                          + list(gap['days'].values())), old_start
    except Exception:
        app.logger.exception("living-list gap use unknown; forgetting purchases")
        return ALL_USED, old_start


def _living_recorded_cooks():
    """What the ledger says now about each cook in the living note's record.

    ``{id: details}`` for a recorded cook that still exists
    (``cook_history.cook_details``: date, week, made), ``{id: None}`` for one
    that is gone. The living merge reads its record under the note lock and
    has no ledger access; an id it does not find here counts as still
    existing with the details it recorded, so a failure (``{}``) only ever
    means "used", never "cancelled". Never raises.
    """
    from lib import inventory_db
    from lib.cook_history import cook_details
    from lib.living_list import stored_counted_cook_ids

    try:
        ids = [int(i) for i in (stored_counted_cook_ids() or ())]
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        conn = inventory_db.connect()
        try:
            rows = {r["id"]: r for r in conn.execute(
                f"SELECT id, date, week, cooked_at, make_again FROM cooks WHERE id IN ({marks})",
                ids)}
            placements: dict = {}
            for p in conn.execute(
                    f"SELECT cook_id, destination, count FROM placements WHERE cook_id IN ({marks})",
                    ids):
                placements.setdefault(p["cook_id"], []).append(p)
        finally:
            conn.close()
        return {str(i): cook_details(rows[i], placements.get(i, ())) if i in rows else None
                for i in ids}
    except Exception:
        app.logger.exception("living-list: recorded cooks unreadable; none cancelled")
        return {}


def _rebuild_living_list(use_pantry: bool = True):
    """Rebuild ``Next 7 Days.md`` for the window that starts today.

    Same return contract as ``_rebuild_shopping_list``. A generator failure
    never clears rows. The one exception is "no week in the window has any
    plan" while the note exists: that is a real empty plan, so the note is
    rebuilt with no generated lines (ticked rows wait for the day roll).
    """
    from lib.par_staples import fallback_items as par_fallback_items
    from lib.living_list import record_from_contributions, save_living_note
    from lib.print_week import window_dates
    from lib import shopping_list_generator as generator
    from lib.today import today

    pantry = pantry_module.load_pantry() if use_pantry else None
    day = today()
    result = generator.generate_shopping_list_for_dates(
        window_dates(day), pantry, contributions=True)
    # Internal: what today's window counted, remembered in the note so the
    # next roll knows what was used.
    counted = record_from_contributions(result.pop('contributions', None))
    dropped_needs, dropped_for = _living_gap_needs(day, set(counted['cooks']))
    if not result['success']:
        if result.get('week_sources') or not _living_note_exists():
            return result, None
        result = {**result, 'success': True, 'lines': [], 'inventory_matches': [],
                  'recipes': [], 'items': [], 'warnings': [result.get('error') or
                                                           'No meal plan covers these dates']}
    lines = result.get('lines') or []
    inventory_matches = result.get('inventory_matches', []) if use_pantry else []
    document = save_living_note(lines, inventory_matches, today=day,
                                fallback_items=par_fallback_items(pantry),
                                counted=counted, dropped_needs=dropped_needs,
                                dropped_for=dropped_for,
                                recorded_cooks=_living_recorded_cooks())
    return result, document


#: Weeks with a shopping-list rebuild in flight, and weeks whose plan changed
#: again while it ran. Both guarded by _SHOPPING_SYNC_LOCK.
_SHOPPING_SYNCING: set = set()
_SHOPPING_SYNC_DIRTY: set = set()
_SHOPPING_SYNC_LOCK = threading.Lock()


def _sync_shopping_list_once(week: str):
    """Bring the week's shopping list in line with its plan. Never raises.

    A plan emptied of every meal yields no generated list; if a list was already
    saved, it is rewritten with no generated demand so stale rows drop off
    (manual and checked rows are kept, exactly as on any regeneration).
    """
    from lib.apple_integration.models import RevisionConflict
    from lib.shopping_note import save_shopping_note

    if week == ROLLING:
        _sync_living_list_once()
        return
    try:
        result, document = _rebuild_shopping_list(week)
        if document is None:
            path = shopping_list_path(paths.shopping_lists_dir(), week)
            if path.exists():
                save_shopping_note(week, [], [], selected_items=[])
            else:
                app.logger.info("shopping auto-sync skipped %s: %s", week, result.get('error'))
    except RevisionConflict as exc:
        # The note has a hand edit the merge can't place; leave it for the
        # Regenerate button, which surfaces the conflict to a person.
        app.logger.warning("shopping auto-sync held for %s: %s", week, exc)
    except Exception:
        app.logger.exception("shopping auto-sync failed for %s", week)


def _sync_living_list_once():
    """Rebuild the living note after a plan change. Never raises, never creates it.

    A held ``RevisionConflict`` is retried once; a second one is logged and
    left for the next plan change or the Regenerate button.
    """
    from lib.apple_integration.models import RevisionConflict

    try:
        for attempt in range(2):
            if not _living_note_exists():
                return
            try:
                result, document = _rebuild_shopping_list(ROLLING)
            except RevisionConflict as exc:
                if attempt:
                    app.logger.warning("living-list auto-sync held: %s", exc)
                continue
            if document is None:
                app.logger.info("living-list auto-sync skipped: %s", result.get('error'))
            return
    except Exception:
        app.logger.exception("living-list auto-sync failed")


def _sync_shopping_list_async(week: str):
    """Rebuild the week's shopping list off the request thread after a plan change.

    ``week`` is an ISO week or ``"rolling"`` (the living list); the two kinds of
    key never collide, so each coalesces on its own.

    Coalesced per week: a burst of planner drags runs at most one rebuild at a
    time, and a change that lands mid-rebuild queues exactly one more pass, so
    the final list always reflects the final plan.
    """
    with _SHOPPING_SYNC_LOCK:
        if week in _SHOPPING_SYNCING:
            _SHOPPING_SYNC_DIRTY.add(week)
            return
        _SHOPPING_SYNCING.add(week)

    def run():
        while True:
            _sync_shopping_list_once(week)
            with _SHOPPING_SYNC_LOCK:
                if week in _SHOPPING_SYNC_DIRTY:
                    _SHOPPING_SYNC_DIRTY.discard(week)
                    continue
                _SHOPPING_SYNCING.discard(week)
                return

    threading.Thread(target=run, name=f"shopping-sync-{week}", daemon=True).start()


def _touches_living_window(weeks) -> bool:
    """Whether any of ``weeks`` overlaps today's window and the living note exists."""
    try:
        from lib.print_week import window_dates
        from lib.today import today

        if not _living_note_exists():
            return False
        covered = {f"{y}-W{w:02d}" for y, w, _ in
                   (d.isocalendar() for d in window_dates(today()))}
        return any(w in covered for w in weeks)
    except Exception:
        app.logger.exception("living-list trigger check failed")
        return False


def _links_imported_weeks() -> set:
    """Weeks the import hook ran for during this request (see
    ``_import_legacy_if_first_write``). Outside a request: none."""
    if not has_request_context():
        return set()
    # On the request, not on `g`: an app context (and so `g`) can outlive one
    # request, and a week cleared then must not count for the next.
    return request.environ.setdefault("kitchenos.links_imported_weeks", set())


def _request_set(key: str) -> set:
    if not has_request_context():
        return set()
    return request.environ.setdefault(key, set())


def _converted_weeks() -> set:
    """Weeks whose markdown meals the import hook turned into cooks during this
    request. The import is at whole batches, so servings can change; every
    response that ran one says so (``report_converted_weeks``)."""
    return _request_set("kitchenos.converted_weeks")


def _backed_up_weeks() -> set:
    """Weeks whose plan file was already snapshotted during this request: one
    snapshot per week per request (the hook's and the regen's were two)."""
    return _request_set("kitchenos.backed_up_weeks")


def _skipped_meals() -> list:
    """Entries a conversion in this request did not carry over (a second
    entry in a slot): week, date, meal, name."""
    if not has_request_context():
        return []
    return request.environ.setdefault("kitchenos.skipped_meals", [])


CONVERTED_MESSAGE = ("{weeks}: its meals were converted from the old format, "
                     "so servings may have changed.")


HEADER_MESSAGE_LIMIT = 1024


def _header_message(message: str, limit: int = HEADER_MESSAGE_LIMIT) -> str:
    """``message`` percent-encoded in at most ``limit`` characters. Cut on a
    character boundary before encoding (so no escape is split), ending "…"."""
    encoded = quote(message)
    if len(encoded) <= limit:
        return encoded
    ellipsis = quote("…")
    out, size = [], len(ellipsis)
    for ch in message:
        piece = quote(ch)
        if size + len(piece) > limit:
            break
        out.append(piece)
        size += len(piece)
    return "".join(out) + ellipsis


def converted_message(weeks, skipped) -> str:
    msg = CONVERTED_MESSAGE.format(weeks=", ".join(weeks))
    if skipped:
        names = "; ".join(f"{s['name']} ({s['date']} {s['meal']})" for s in skipped)
        msg += (f" Not carried over (only the first meal in a slot is): {names}."
                " The previous file is kept in the week's history.")
    return msg


@app.after_request
def report_converted_weeks(response):
    weeks = sorted(_converted_weeks())
    if not weeks:
        return response
    skipped = list(_skipped_meals())
    message = converted_message(weeks, skipped)
    response.headers["X-KitchenOS-Converted-Weeks"] = ",".join(weeks)
    # Percent-encoded: a header is latin-1, a recipe name need not be.
    # Percent-encoded and capped (the full text is in the JSON body): a long
    # header can be refused by the proxies in front of the app.
    response.headers["X-KitchenOS-Converted-Message"] = _header_message(message)
    if response.is_json and not response.direct_passthrough:
        body = response.get_json(silent=True)
        if isinstance(body, dict):
            body.setdefault("converted_weeks", weeks)
            body.setdefault("converted_message", message)
            body.setdefault("skipped_meals", skipped)
            response.set_data(json.dumps(body))
    return response


def _regen_weeks(*weeks):
    from lib import week_view
    weeks = {w for w in weeks if w}
    if _touches_living_window(weeks):
        _sync_shopping_list_async(ROLLING)
    imported = _links_imported_weeks()
    for wk in weeks:
        try:
            # No wipe (week_view.write_week_markdown): a file whose meals the
            # new view would drop is only replaced for a week the import hook
            # ran for, before this request's mutation.
            week_view.write_week_markdown(wk, links_imported=wk in imported,
                                          backup=wk not in _backed_up_weeks())
        except Exception as e:
            print(f"Warning: week view regen failed for {wk}: {e}", file=sys.stderr)
        # The plan just changed, so the prep tasks are stale. Rebuild them now,
        # off-request, rather than making the next visitor of /prep wait.
        _precompute_tasks_async(wk)
        # Same for the shopping list: it follows the planner on its own.
        _sync_shopping_list_async(wk)


def _sync_cook_history(*recipes):
    """Refresh cook stats on the affected recipe notes.

    Best-effort by design: this is bookkeeping that accrues over time, so a
    missing or unwritable note must never fail the ledger write that triggered
    it. The ledger is the source of truth; the frontmatter is a convenience
    view that the next cook will refresh anyway.
    """
    from lib import cook_history
    for recipe in {r for r in recipes if r}:
        try:
            cook_history.sync_recipe(recipe)
        except Exception as e:
            print(f"Warning: cook history sync failed for {recipe}: {e}", file=sys.stderr)

    # The On Track view reads from the ledger, so it goes stale the moment a
    # cook or verdict lands. Same best-effort contract as above.
    try:
        from lib import on_track
        on_track.write_note()
    except Exception as e:
        print(f"Warning: On Track regen failed: {e}", file=sys.stderr)


@app.route('/api/day-board', methods=['GET'])
@require_token
@_ledger_error
def api_day_board():
    """The day board's read model: seven day rows from ``?start=``."""
    from lib import day_board
    start, error = _window_start_or_error(request.args.get('start'), json_errors=True)
    if error:
        return error
    return jsonify(day_board.board(start, _resolve_recipes_dir()))


@app.route('/api/day-board/move', methods=['POST'])
@require_token
@_ledger_error
def api_day_board_move():
    """One board gesture: a tile, a pile or a frozen serving goes somewhere.

    Every drag, pill, Freeze button and "Move to…" choice is this call, so each
    is undone the same way: the move is logged to ``command_log`` with a
    before/after snapshot, and Undo is ``POST /api/command/<id>/undo``.
    Replies with the fresh board, so the page keeps no state of its own.
    """
    from lib import day_board, serving_ledger
    from lib.command import log as command_log

    data = request.get_json(force=True, silent=True) or {}
    source, target = data.get('source') or {}, data.get('target') or {}
    start, error = _window_start_or_error(data.get('start'), json_errors=True)
    if error:
        return error
    try:
        cook = serving_ledger.get_cook(int(source.get('cook_id') or 0))
    except (TypeError, ValueError):
        cook = None
    if cook is None:
        return jsonify({"error": "cook not found"}), 404

    # No wipe: every week this move can change is cleared before the mutation.
    weeks = day_board.weeks_touched(cook, day_board.target_dates(target))
    _import_legacy_if_first_write(*weeks)
    result = day_board.move(source, target, data.get('count'))
    _regen_weeks(*result["weeks"])
    _sync_cook_history(result["recipe"])

    command_id = command_log.create(result["label"], {"screen": "board"})
    command_log.update(command_id, status="done", undo=result["undo"],
                       response={"status": "done", "lines": [result["label"]]})

    payload = day_board.board(start, _resolve_recipes_dir())
    payload["undo"] = {"command_id": command_id, "label": result["label"]}
    return jsonify(payload)


@app.route('/api/week-board/<week>', methods=['GET'])
@require_token
@_ledger_error
def api_week_board(week):
    from lib import serving_ledger
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400
    from lib import week_view
    board = serving_ledger.week_board(week, _resolve_recipes_dir())
    # A mixed week (a foreign leftover beside markdown meals) opens on the
    # board; its markdown meals are listed read-only until it is converted.
    board["unimported_meals"] = week_view.unimported_meals(week)
    return jsonify(board)


def _real_iso_week(week: str) -> bool:
    """``YYYY-Www`` naming a week that exists (not W00, W54+, or W53 of a
    52-week year)."""
    match = re.match(r'^(\d{4})-W(\d{2})$', week)
    if not match:
        return False
    try:
        date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
    except ValueError:
        return False
    return True


@app.route('/api/week-board/<week>/convert', methods=['POST'])
@require_token
@_ledger_error
def api_week_board_convert(week):
    """Convert a mixed week: the same import hook and regen every ledger write
    on that week runs, without a write of its own. Its markdown meals become
    cooks at whole batches; the response says so (``converted_weeks``)."""
    from lib import paths
    if not _real_iso_week(week):
        # W00, W54+, or W53 of a 52-week year: no such week, nothing queued.
        return jsonify({"error": f"No such week: {week}. Expected an ISO week, YYYY-WNN"}), 400
    plan_file = paths.meal_plans_dir() / f"{week}.md"
    if plan_file.exists():
        try:
            plan_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return jsonify({"error": f"The plan file for {week} could not be read, "
                                     f"so nothing was converted ({e.__class__.__name__})."}), 400
    _import_legacy_if_first_write(week)
    _regen_weeks(week)
    return jsonify({"status": "ok", "converted_weeks": sorted(_converted_weeks())})


def _import_legacy_if_first_write(*weeks):
    """Pre-mutation hook: before the FIRST ledger cook lands in a week,
    convert a hand-edited plan file's [[links]] into ledger cooks — backing
    the file up first — so the post-mutation ``_regen_weeks`` renders the
    converted week instead of clobbering it.

    The backup is unconditional whenever the plan file exists, even a
    linkless/notes-only file: any first ledger write into an existing plan
    file is about to overwrite hand-authored content, whether or not that
    content happens to contain a [[link]] worth importing.

    Placements-only weeks (a foreign placement already dragged in from
    another week's cook, but no cook of this week's own yet) now import
    too — safe because ``lib.week_view.import_legacy_week`` strips
    ``(leftover`` lines before parsing, so it can't double-count a
    placement that's already backed by a cook elsewhere. The import guard
    is therefore keyed on cooks only, not placements.

    Must run BEFORE the mutation: afterwards the week has a cook row and
    the no-cooks guard can never fire again — and, for a delete, the
    placement a written-back ``[[X]]`` line duplicates is gone, so the line
    could no longer be recognised (``stored_twice``).

    **No wipe (the one rule).** Every route that regenerates a week calls
    this first for that week, deletes and moves included. Each week it
    clears — no file, nothing to import, a week with cooks of its own (its
    file is the ledger's mirror), or an import that succeeded — is recorded
    for this request, and ``_regen_weeks`` lets ``write_week_markdown``
    replace real links only for those weeks. A route that forgets the call,
    or a failed backup or import, leaves the file alone instead of wiping it.
    "Cooks of its own" is ``day_summary.has_own_cooks``: by ``cooks.week`` OR
    ``cooks.date``, so a week holding another week's cook by date (whose file
    shows that cook as a plain ``[[X]] xN`` anchor) is not imported again.
    """
    from lib import day_summary, serving_ledger, week_view, paths
    cleared = _links_imported_weeks()
    for wk in {w for w in weeks if w}:
        if not re.match(r'^\d{4}-W\d{2}$', wk):
            continue
        plan_file = paths.meal_plans_dir() / f"{wk}.md"
        if not plan_file.exists():
            cleared.add(wk)
            continue
        try:
            text = plan_file.read_text(encoding="utf-8")
            # `.history` has no pruning: a file the ledger would render
            # line for line (a skeleton, an up-to-date mirror) is not snapshotted.
            hand = wk not in _backed_up_weeks() and week_view.holds_hand_content(wk, text)
        except Exception as e:
            # Unreadable, not UTF-8, or the render failed: nothing to import,
            # and the week is not cleared, so the regen leaves the file alone.
            # Never a 500 — this runs for every week a write touches.
            app.logger.warning("legacy import skipped for %s: plan file unusable (%s)", wk, e)
            continue
        if hand:
            try:
                create_backup(plan_file)
            except Exception as e:
                print(f"Warning: legacy backup failed for {wk}: {e}", file=sys.stderr)
                continue
            _backed_up_weeks().add(wk)
        if "[[" not in text:
            cleared.add(wk)
            continue
        if day_summary.has_own_cooks(wk):
            cleared.add(wk)
            continue
        try:
            if week_view.import_legacy_week(wk, skipped=_skipped_meals()):
                _converted_weeks().add(wk)
            cleared.add(wk)
            # The import creates cooks in bulk, bypassing the per-cook hook in
            # api_cook_create — so without this the converted week's recipes
            # never learn their yield, and the notes look untouched even though
            # the ledger has rows. Reported as "I don't see this on the recipe
            # page anywhere".
            _sync_cook_history(*[c["recipe"]
                                 for c in serving_ledger.cooks_for_week(wk)])
        except Exception as e:
            # The backup (taken first) preserves the hand-edited content
            # even if conversion fails and the regen rewrites the file.
            print(f"Warning: legacy import failed for {wk}: {e}", file=sys.stderr)


@app.route('/api/week-board/<week>/import-legacy', methods=['POST'])
@require_token
@_ledger_error
def api_week_board_import_legacy(week):
    """One-time conversion of a hand-edited week to the serving ledger.

    Thin wrapper over ``lib.week_view.import_legacy_week`` (the mutation
    routes run the same conversion server-side before the first ledger
    write into a legacy week). Guarded against re-import: 409 if the week
    already has ledger rows (cooks or placements).
    """
    from lib import serving_ledger, week_view
    if not _real_iso_week(week):
        return jsonify({"error": f"No such week: {week}. Expected an ISO week, YYYY-WNN"}), 400
    if serving_ledger.cooks_for_week(week) or serving_ledger.placements_for_week(week):
        return jsonify({"error": "week already has ledger rows"}), 409

    imported = week_view.import_legacy_week(week, skipped=_skipped_meals())
    if imported:
        _converted_weeks().add(week)       # reported like any other conversion
    _links_imported_weeks().add(week)
    _regen_weeks(week)
    _sync_cook_history(*[c["recipe"] for c in serving_ledger.cooks_for_week(week)])
    return jsonify({"imported": imported})


@app.route('/api/cooks', methods=['POST'])
@require_token
@_ledger_error
def api_cook_create():
    from lib import serving_ledger
    data = request.get_json(force=True, silent=True) or {}

    # Absorb a double-tap. Returns 200 (not 201) so a caller can tell the
    # difference between creating and matching. See find_recent_duplicate for
    # why the window is seconds rather than a uniqueness constraint — cooking
    # the same dish twice in a week is legitimate; doing it twice in three
    # seconds is a button that didn't look like it worked.
    unslotted = not data.get('date') or not data.get('meal')
    existing = serving_ledger.find_recent_duplicate(
        data.get('recipe'), data.get('week'), data.get('date'), data.get('meal'),
        COOK_DEDUPE_WINDOW_S, any_slot=unslotted)
    if existing is not None:
        return jsonify(existing), 200

    # Never create an unplaced cook: it would show only in the planner's
    # Unscheduled tray. A missing meal means dinner; a missing date means the
    # first free night of that meal in the week (serving_ledger.default_slot).
    if unslotted and re.match(r'^\d{4}-W\d{2}$', data.get('week') or ''):
        data['meal'] = data.get('meal') or 'dinner'
        data['date'] = data.get('date') or serving_ledger.default_slot(
            data['week'], data['meal'])

    # C1: a hand-edited legacy week must be converted (import + backup)
    # BEFORE its first ledger row lands, or the regen below clobbers it.
    _import_legacy_if_first_write(
        data.get('week'),
        _iso_week_of(data["date"]) if data.get("date") else None)
    # A caller that names no servings (the Claude connector) gets the
    # recipe's own servings x scale: the rule the command bar uses.
    scale = float(data.get('scale', 1.0))
    servings = data.get('servings_produced')
    if servings is None and data.get('recipe'):
        from lib import week_view
        servings = week_view.recipe_base_servings(data['recipe']) * scale
    cook = serving_ledger.create_cook(
        recipe=data.get('recipe'), week=data.get('week'),
        scale=scale,
        servings_produced=servings,
        date=data.get('date'), meal=data.get('meal'),
        initial_placement_count=float(data.get('initial_placement_count', 1.0)),
        notes=data.get('notes'))
    _regen_weeks(cook["week"], _iso_week_of(data["date"]) if data.get("date") else None)
    _sync_cook_history(cook["recipe"])
    return jsonify(_with_dislike_hits(cook, [cook["recipe"]])), 201


def _with_dislike_hits(payload: dict, recipes) -> dict:
    """Attach `dislike_hits` to a placement response when any recipe has one.

    Warn, never block: the row is already committed, and the user may have
    swapped the ingredient by hand. A deterministic string match against
    `My Meal System.md` (lib/dislike_guard.py) — no model, so it is safe on a
    request path. The key is absent when there is nothing to say, so existing
    clients see an unchanged payload.
    """
    from lib import dislike_guard
    try:
        hits = dislike_guard.warning_for(recipes)
    except Exception:
        hits = []
    return {**payload, "dislike_hits": hits} if hits else payload


def _dislike_banner(recipes) -> str:
    """HTML warning card for the Obsidian add-to-meal-plan pages; '' if clean."""
    from html import escape
    from lib import dislike_guard
    try:
        hits = dislike_guard.warning_for(recipes)
    except Exception:
        hits = []
    if not hits:
        return ''
    rows = ''.join(f'<li>{escape(h["recipe"])}: {escape(h["item"])}</li>' for h in hits)
    return (f'<div class="card warn" style="margin:1rem 0"><strong>Heads up — contains something you '
            f'dislike</strong><ul>{rows}</ul></div>')


def _apply_cook_patch(cook_id, data) -> tuple:
    """Update one cook and spend the pantry if this was the cooked_at transition.

    Extracted so `PATCH /api/cooks/<id>` and `PATCH /api/bundles/<id>` cannot
    drift: the transition rule below is the only thing standing between a plate's
    single 🍳 and N double-spends.

    Returns ``(before, updated, consumption)``; ``consumption`` is None when this
    patch did not consume. Raises ValueError for an unknown cook so the two
    callers can shape their own 404s.
    """
    from lib import serving_ledger
    before = serving_ledger.get_cook(cook_id)
    if before is None:
        raise LookupError(f"cook {cook_id} not found")
    updated = serving_ledger.update_cook(cook_id, **data)

    # Gated on the NULL -> set transition, not on the field being present, so
    # re-PATCHing an already-cooked row (or editing its note afterwards) cannot
    # spend the pantry twice.
    consumption = None
    if before.get("cooked_at") is None and updated.get("cooked_at"):
        # Shared with the nightly sweep, deliberately: whichever notices the
        # cook happened, the pantry is spent the same way, once, with the same
        # never-raise behaviour. See lib/cook_sweep.consume_for_cook.
        consumption = cook_sweep.consume_for_cook(updated)
    return before, updated, consumption


@app.get('/api/cooks/<int:cook_id>')
@require_token
@_ledger_error
def api_cook_get(cook_id):
    """Resolve a persisted native cook identity without reconstructing its title."""
    from lib import serving_ledger
    cook = serving_ledger.get_cook(cook_id)
    if cook is None:
        return jsonify(error='Cook not found'), 404
    return jsonify(cook)


@app.route('/api/cooks/<int:cook_id>', methods=['PATCH'])
@require_token
@_ledger_error
def api_cook_update(cook_id):
    # Recording a cook is what closes the inventory loop, and it closes
    # server-side — in _apply_cook_patch — so that every surface which can mark
    # something cooked spends the pantry exactly once, whether that's the
    # board's 🍳, a phone, an intent, or the nightly sweep. Before this,
    # consumption lived in a client-side call the board made alongside its
    # PATCH, so only that one button closed it: inventory had 0 of 239 rows ever
    # use-stamped, and `POST /api/cook` had been called four times in the
    # system's life.
    data = request.get_json(force=True, silent=True) or {}
    from lib import serving_ledger
    current = serving_ledger.get_cook(cook_id)
    if current is not None and data.get("date"):
        # A new date can take the cook's line out of a week's view (no wipe).
        # Only then: a verdict tap must not snapshot the week each time.
        _import_legacy_if_first_write(
            current["week"],
            _iso_week_of(current["date"]) if current.get("date") else None,
            _iso_week_of(data["date"]) if isinstance(data["date"], str) else None)
    try:
        before, updated, consumption = _apply_cook_patch(cook_id, data)
    except LookupError:
        return jsonify({"error": "cook not found"}), 404

    _regen_weeks(before["week"], updated["week"])
    # Both names: a recipe rename must refresh the note it left as well.
    _sync_cook_history(before["recipe"], updated["recipe"])
    # The summary rides along so the caller can render "what this spent" without
    # asking again. The board used to POST /api/cook for exactly that, after this
    # PATCH had already consumed — spending the pantry twice, since
    # `consume_recipe` is not idempotent. `None` means nothing was spent (this
    # PATCH wasn't a cooked_at transition, or consumption failed and was logged).
    return jsonify({**updated, "consumption": consumption})


# --- Bundles: a composite plate on the board --------------------------------
#
# A plate is N ordinary cooks sharing a bundle_id, so there is no "bundle" row to
# GET — /api/week-board/<week> already carries bundle_id/bundle_name on every
# cook (get_cook does SELECT *) and the client groups them. These routes exist
# only for the operations that must act on the whole plate at once.

# Fields it makes sense to set across a whole plate. `scale` is deliberately
# absent: scaling a plate up usually means more protein, not more rice, so it
# stays a per-member PATCH on /api/cooks/<id>.
_BUNDLE_PATCH_FIELDS = {"cooked_at", "make_again", "cook_note"}


@app.route('/api/bundles', methods=['POST'])
@require_token
@_ledger_error
def api_bundle_create():
    """Place a composite plate on a week.

    Body: {meal_name, week, date, meal, scale?}. `meal_name` is the plate,
    `meal` is the slot — matching the /add-to-meal-plan form's vocabulary rather
    than inventing a third naming for the same two things.
    """
    from lib import meal_bundle, serving_ledger
    data = request.get_json(force=True, silent=True) or {}
    week = data.get('week')
    meal_name = data.get('meal_name')

    # Absorb a double-tap before anything else. This matters more than the
    # per-cook version: without it a second tap creates 2N rows, not one dupe.
    existing = serving_ledger.find_recent_bundle(
        meal_name, week, data.get('date'), data.get('meal'),
        COOK_DEDUPE_WINDOW_S)
    if existing is not None:
        return jsonify(existing), 200

    # A hand-edited legacy week must be converted (import + backup) BEFORE its
    # first ledger row lands, or the regen below clobbers it — and afterwards the
    # week has cooks, so the no-cooks guard could never fire again.
    _import_legacy_if_first_write(
        week, _iso_week_of(data["date"]) if data.get("date") else None)
    try:
        bundle = meal_bundle.place_meal(
            meal_name, week, data.get('date'), data.get('meal'),
            scale=float(data.get('scale', 1.0)))
    except ValueError as exc:
        # "not found" is a missing resource, not a malformed request.
        if "not found" in str(exc):
            return jsonify({"error": str(exc)}), 404
        raise
    _regen_weeks(bundle["week"],
                 _iso_week_of(data["date"]) if data.get("date") else None)
    # Every member, so each sub-recipe's note learns it was cooked. Syncing only
    # the first is the omission the legacy-import path already had reported
    # against it as "I don't see this on the recipe page anywhere".
    _sync_cook_history(*[c["recipe"] for c in bundle["cooks"]])
    return jsonify(_with_dislike_hits(bundle, [c["recipe"] for c in bundle["cooks"]])), 201


@app.route('/api/bundles/<bundle_id>/move', methods=['POST'])
@require_token
@_ledger_error
def api_bundle_move(bundle_id):
    """Move a whole plate to another slot. All members or none."""
    from lib import serving_ledger
    data = request.get_json(force=True, silent=True) or {}
    if serving_ledger.get_bundle(bundle_id) is None:
        return jsonify({"error": "bundle not found"}), 404
    bundle = serving_ledger.move_bundle(bundle_id, data.get('date'),
                                        data.get('meal'))
    # One week: move_bundle rejects a date outside the members' week.
    _regen_weeks(bundle["week"])
    _sync_cook_history(*[c["recipe"] for c in bundle["cooks"]])
    return jsonify(bundle)


@app.route('/api/bundles/<bundle_id>', methods=['PATCH'])
@require_token
@_ledger_error
def api_bundle_update(bundle_id):
    """Set a bundle-wide field on every member — cooked, verdict, or note.

    The verdict is why this exists: without it one plate generates three separate
    "was this worth making?" nudges for what was one dinner.
    """
    from lib import serving_ledger
    data = request.get_json(force=True, silent=True) or {}
    if not data:
        return jsonify({"error": "no fields to update"}), 400
    unknown = set(data) - _BUNDLE_PATCH_FIELDS
    if unknown:
        return jsonify({
            "error": f"not settable across a bundle: {', '.join(sorted(unknown))}"
                     f" (allowed: {', '.join(sorted(_BUNDLE_PATCH_FIELDS))})"
        }), 400

    bundle = serving_ledger.get_bundle(bundle_id)
    if bundle is None:
        return jsonify({"error": "bundle not found"}), 404

    updated, consumption = [], []
    for member in bundle["cooks"]:
        _before, after, spent = _apply_cook_patch(member["id"], dict(data))
        updated.append(after)
        if spent is not None:
            consumption.append(spent)

    _regen_weeks(bundle["week"])
    _sync_cook_history(*[c["recipe"] for c in updated])
    return jsonify({"bundle_id": bundle_id,
                    "bundle_name": bundle["bundle_name"],
                    "cooks": updated, "consumption": consumption})


@app.route('/api/bundles/<bundle_id>', methods=['DELETE'])
@require_token
@_ledger_error
def api_bundle_delete(bundle_id):
    """Remove a whole plate from the week."""
    from lib import serving_ledger
    bundle = serving_ledger.get_bundle(bundle_id)
    if bundle is None:
        return jsonify({"error": "bundle not found"}), 404
    # Collected before the delete: afterwards the rows are gone and with them
    # the weeks that need regenerating.
    affected = [bundle["week"]] + [
        _iso_week_of(p["date"]) for c in bundle["cooks"]
        for p in c["placements"] if p.get("date")]
    _import_legacy_if_first_write(*affected)   # no wipe: before the delete
    removed = serving_ledger.delete_bundle(bundle_id)
    _regen_weeks(*affected)
    _sync_cook_history(*[c["recipe"] for c in removed])
    return jsonify({"status": "deleted", "cooks": len(removed)})


@app.post('/api/cooks/<int:cook_id>/schedule')
@require_token
@_ledger_error
def api_cook_schedule(cook_id):
    from lib import serving_ledger
    data = request.get_json(silent=True)
    required = {'date','meal','start','timezone','duration_minutes','servings_to_eat'}
    if not isinstance(data, dict) or not required <= set(data) or set(data) - required - {'expected_unplaced'}:
        return jsonify(error='Choose date, meal, time, timezone, duration and servings'), 400
    if 'expected_unplaced' in data and type(data['expected_unplaced']) is not bool:
        return jsonify(error='Expected placement must be a boolean'), 400
    if serving_ledger.get_cook(cook_id) is None:
        return jsonify(error='Cook not found'), 404
    saved = serving_ledger.schedule_cook(cook_id, **data)
    _regen_weeks(saved['cook']['week'])
    return jsonify(saved)


@app.delete('/api/cooks/<int:cook_id>/schedule')
@require_token
@_ledger_error
def api_cook_unschedule(cook_id):
    from lib import serving_ledger
    if serving_ledger.get_cook(cook_id) is None:
        return jsonify(error='Cook not found'), 404
    return jsonify(cook=serving_ledger.unschedule_cook(cook_id), schedule=None)


@app.route('/api/cooks/<int:cook_id>/move', methods=['POST'])
@require_token
@_ledger_error
def api_cook_move(cook_id):
    """Move a scheduled cook to another slot, home servings included.

    Distinct from PATCH /api/cooks/<id>, which is a field-setter: this rewrites
    placement rows as well, so it says so in its name rather than making
    {"date": ...} mean two different things depending on the caller.
    """
    from lib import serving_ledger
    data = request.get_json(force=True, silent=True) or {}
    cook = serving_ledger.get_cook(cook_id)
    if cook is None:
        return jsonify({"error": "cook not found"}), 404
    cook = serving_ledger.move_cook(cook_id, data.get('date'), data.get('meal'))
    # One week, not two: move_cook rejects a date outside the cook's week.
    _regen_weeks(cook["week"])
    _sync_cook_history(cook["recipe"])
    return jsonify(cook)


@app.route('/api/cooks/<int:cook_id>', methods=['DELETE'])
@require_token
@_ledger_error
def api_cook_delete(cook_id):
    from lib import serving_ledger
    cook = serving_ledger.get_cook(cook_id)
    if cook is None:
        return jsonify({"error": "cook not found"}), 404
    affected = [cook["week"]] + [_iso_week_of(p["date"])
                                 for p in cook["placements"] if p.get("date")]
    # No wipe: a week holding one of its leftovers beside meals of its own is
    # imported while the placement still exists (stored_twice needs it).
    _import_legacy_if_first_write(*affected)
    serving_ledger.delete_cook(cook_id)
    _regen_weeks(*affected)
    _sync_cook_history(cook["recipe"])
    return jsonify({"status": "deleted"})


@app.route('/api/cooks/<int:cook_id>/freeze-rest', methods=['POST'])
@require_token
@_ledger_error
def api_cook_freeze_rest(cook_id):
    """Bank a cook's leftover servings in the freezer, in one press.

    Cooking six and eating one leaves five the ledger calls "unassigned" — real
    food that nothing displayed and nothing reminded you about. Turning that
    remainder into a rotation is the whole point of batch cooking, and it was
    previously reachable only by hand-typing a placement count.

    A no-op when nothing is left over, so a double-tap on a phone returns the
    same cook rather than a 400.
    """
    from lib import serving_ledger
    cook = serving_ledger.get_cook(cook_id)
    if cook is None:
        return jsonify({"error": "cook not found"}), 404
    if cook["unassigned"] > 0:
        serving_ledger.add_placement(cook_id, "freezer", cook["unassigned"])
        cook = serving_ledger.get_cook(cook_id)
    _regen_weeks(cook["week"])
    return jsonify(cook)


@app.route('/api/freezer', methods=['GET'])
@require_token
def api_freezer():
    """What's banked in the freezer, grouped by recipe and oldest first.

    The read half of a destination the ledger has always been able to write.
    ``totals`` is the number that answers "do I need to cook tonight?" — it sums
    only servings whose macros survived the plausibility gate, so an unpriced
    recipe still contributes servings without contributing a made-up gram.
    """
    from lib import serving_ledger
    rows = serving_ledger.freezer_summary(_resolve_recipes_dir())
    return jsonify({
        "freezer": rows,
        "totals": {
            "servings": round(sum(r["servings"] for r in rows), 3),
            "protein": round(sum(r["total_protein"] or 0 for r in rows), 1),
            "calories": round(sum(r["total_calories"] or 0 for r in rows), 1),
        },
    })


#: Seconds within which the same sentence on the same screen is one command.
COMMAND_DEDUPE_WINDOW_S = 5.0
COMMAND_MAX_CHARS = 500


def _command_today():
    """The kitchen's "today". A function so tests can freeze the clock."""
    from datetime import date as _date
    return _date.today()


def _command_respond(command_id, text, context, answers, confirmed):
    """Plan the command and, if nothing is in the way, run it. Returns the payload."""
    from lib.command import decider, executor, log as command_log, planner
    from lib.command.resolve import Kitchen

    kitchen = Kitchen.load(_command_today(),
                           extra_weeks=[context["week"]] if context.get("week") else [])
    outcome = planner.plan(text, context, kitchen, decider.default(), answers)

    if isinstance(outcome, planner.Failure):
        payload = {"status": "failed", "reason": outcome.reason}
        command_log.update(command_id, status="failed", answers=answers, response=payload)
        return payload

    if isinstance(outcome, planner.Question):
        payload = {"status": "ask", "command_id": command_id, "key": outcome.key,
                   "question": outcome.text,
                   "options": [{"id": o.id, "label": o.label} for o in outcome.options]}
        command_log.update(command_id, status="ask", answers=answers, response=payload)
        return payload

    actions = [a.to_json() for a in outcome.actions]
    if outcome.confirm and not confirmed:
        payload = {"status": "confirm", "command_id": command_id,
                   "lines": outcome.confirm, "actions": actions}
        command_log.update(command_id, status="confirm", answers=answers,
                           plan=actions, response=payload)
        return payload

    # A hand-edited legacy week must be converted before its first ledger row lands.
    _import_legacy_if_first_write(*planner.weeks_touched(outcome))
    result = executor.run(outcome, kitchen)
    if not result.ok:
        payload = {"status": "failed", "reason": result.error}
        command_log.update(command_id, status="failed", answers=answers,
                           plan=actions, response=payload)
        return payload

    _regen_weeks(*result.weeks)
    _sync_cook_history(*result.recipes)
    from lib.command.destinations import href_for
    payload = {"status": "done", "command_id": command_id,
               "undo": executor.undoable(result.undo), "lines": result.lines,
               "warnings": result.warnings, "navigate": result.navigate,
               "href": href_for(result.navigate), "actions": actions}
    command_log.update(command_id, status="done", answers=answers, plan=actions,
                       response=payload, undo=result.undo)
    return payload


@app.route('/api/command', methods=['POST'])
@require_token
def api_command():
    """Run one spoken or typed command. Body: {text, context}. See docs/API.md."""
    from lib.command import context as command_context, log as command_log

    data = request.get_json(force=True, silent=True) or {}
    text = data.get('text')
    if not isinstance(text, str) or not text.strip() or len(text) > COMMAND_MAX_CHARS:
        return jsonify({"error": f"'text' is required (1-{COMMAND_MAX_CHARS} characters)"}), 400
    text = text.strip()
    try:
        context = command_context.validate(data.get('context'))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    repeat = command_log.recent_duplicate(text, context, COMMAND_DEDUPE_WINDOW_S)
    if repeat is not None:
        return jsonify(repeat["response"])
    command_id = command_log.create(text, context)
    return jsonify(_command_respond(command_id, text, context, {}, False))


@app.route('/api/command/<int:command_id>/answer', methods=['POST'])
@require_token
def api_command_answer(command_id):
    """Answer a paused command. Body: {option: <id>} for ask, {confirm: bool} for confirm."""
    from lib.command import log as command_log

    command = command_log.get(command_id)
    if command is None:
        return jsonify({"error": "command not found"}), 404
    if command["status"] not in ("ask", "confirm"):
        return jsonify({"error": "this command is not waiting for an answer"}), 409
    data = request.get_json(force=True, silent=True) or {}
    answers = dict(command["answers"])

    if command["status"] == "confirm":
        if data.get("confirm") is not True:
            payload = {"status": "failed", "reason": "Cancelled."}
            command_log.update(command_id, status="failed", response=payload)
            return jsonify(payload)
        return jsonify(_command_respond(command_id, command["text"], command["context"],
                                        answers, True))

    offered = [o["id"] for o in command["response"]["options"]]
    if data.get("option") not in offered:
        return jsonify({"error": "'option' must be one of the offered ids"}), 400
    answers[command["response"]["key"]] = data["option"]
    return jsonify(_command_respond(command_id, command["text"], command["context"],
                                    answers, False))


@app.route('/api/command/<int:command_id>/undo', methods=['POST'])
@require_token
def api_command_undo(command_id):
    """Reverse a finished command. Refused if what it touched has changed since."""
    from lib.command import executor, log as command_log

    command = command_log.get(command_id)
    if command is None:
        return jsonify({"error": "command not found"}), 404
    if command["status"] != "done" or not executor.undoable(command["undo"]):
        return jsonify({"error": "Nothing to undo."}), 409
    _import_legacy_if_first_write(*command["undo"].get("weeks", []))   # no wipe
    ok, reason = executor.undo(command["undo"])
    if not ok:
        return jsonify({"status": "refused", "reason": reason}), 409
    command_log.update(command_id, status="undone")
    _regen_weeks(*command["undo"].get("weeks", []))
    _sync_cook_history(*command["undo"].get("recipes", []))
    return jsonify({"status": "undone"})


def _start_background(fn):
    """Run fn on a daemon thread. A seam so tests can observe it without threads."""
    threading.Thread(target=fn, daemon=True).start()


@app.route('/api/command/warm', methods=['POST'])
@require_token
def api_command_warm():
    """Load the decider model when the command bar opens. Never waits, never errors."""
    from lib import llm_gate
    from lib.command import decider
    if not llm_gate.allowed():
        return jsonify({"status": "skipped"}), 202
    _start_background(decider.warm)
    return jsonify({"status": "warming"}), 202


@app.route('/api/placements', methods=['POST'])
@require_token
@_ledger_error
def api_placement_create():
    from lib import serving_ledger
    data = request.get_json(force=True, silent=True) or {}
    cook_id = int(data.get('cook_id', 0))
    if serving_ledger.get_cook(cook_id) is None:
        return jsonify({"error": "cook not found"}), 404
    # C1: dropping a serving into a hand-edited legacy week converts it first.
    if data.get('date'):
        _import_legacy_if_first_write(_iso_week_of(data['date']))
    p = serving_ledger.add_placement(
        cook_id=cook_id,
        destination=data.get('destination'),
        count=float(data.get('count', 0)),
        date=data.get('date'), meal=data.get('meal'))
    cook = serving_ledger.get_cook(p["cook_id"])
    _regen_weeks(cook["week"], _iso_week_of(p["date"]) if p.get("date") else None)
    return jsonify(p), 201


@app.route('/api/placements/<int:pid>', methods=['PATCH'])
@require_token
@_ledger_error
def api_placement_update(pid):
    from lib import serving_ledger, inventory_db
    data = request.get_json(force=True, silent=True) or {}
    conn = inventory_db.connect()
    try:
        before = conn.execute("SELECT * FROM placements WHERE id = ?", (pid,)).fetchone()
    finally:
        conn.close()
    if before is None:
        return jsonify({"error": "placement not found"}), 404
    # C1: patching a serving's date into a hand-edited legacy week converts
    # it first (same wiring as create/move — this was the one mutating
    # ledger route missing it).
    # The week it leaves is regenerated too (no wipe).
    _import_legacy_if_first_write(
        _iso_week_of(data['date']) if data.get('date') else None,
        _iso_week_of(before["date"]) if before["date"] else None)
    p = serving_ledger.update_placement(pid, **data)
    cook = serving_ledger.get_cook(p["cook_id"])
    _regen_weeks(cook["week"],
                 _iso_week_of(before["date"]) if before["date"] else None,
                 _iso_week_of(p["date"]) if p.get("date") else None)
    return jsonify(p)


@app.route('/api/placements/<int:pid>', methods=['DELETE'])
@require_token
@_ledger_error
def api_placement_delete(pid):
    from lib import serving_ledger, inventory_db
    conn = inventory_db.connect()
    try:
        row = conn.execute("SELECT * FROM placements WHERE id = ?", (pid,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return jsonify({"error": "placement not found"}), 404
    cook = serving_ledger.get_cook(row["cook_id"])
    week = _iso_week_of(row["date"]) if row["date"] else None
    # No wipe: before the delete, while the placement still explains a
    # written-back [[X]] line in that week (stored_twice).
    _import_legacy_if_first_write(cook["week"], week)
    serving_ledger.delete_placement(pid)
    _regen_weeks(cook["week"], week)
    return jsonify({"status": "deleted"})


@app.route('/api/placements/<int:pid>/move', methods=['POST'])
@require_token
@_ledger_error
def api_placement_move(pid):
    from lib import serving_ledger, inventory_db
    data = request.get_json(force=True, silent=True) or {}
    conn = inventory_db.connect()
    try:
        before = conn.execute("SELECT * FROM placements WHERE id = ?", (pid,)).fetchone()
    finally:
        conn.close()
    if before is None:
        return jsonify({"error": "placement not found"}), 404
    # C1: moving a serving into a hand-edited legacy week converts it first;
    # so does the week it leaves (no wipe), while the placement still exists.
    left = _iso_week_of(before["date"]) if before["date"] else None
    _import_legacy_if_first_write(
        _iso_week_of(data['date']) if data.get('date') else None, left)
    result = serving_ledger.move_servings(
        pid, count=float(data.get('count', 0)),
        destination=data.get('destination'),
        date=data.get('date'), meal=data.get('meal'))
    cook = serving_ledger.get_cook(result["to"]["cook_id"])
    # The week it left, always: a whole placement moved to the freezer
    # returns "from": None, and that week's view used to go stale.
    weeks = [cook["week"], left]
    for part in (result.get("from"), result.get("to")):
        if part and part.get("date"):
            weeks.append(_iso_week_of(part["date"]))
    _regen_weeks(*weeks)
    return jsonify(result)


@app.route('/api/suggest-meal', methods=['POST'])
@require_token
def api_suggest_meal():
    """Suggest a recipe for an empty meal slot based on ingredient overlap."""
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Request body required"}), 400

    week = data.get("week")
    day = data.get("day")
    meal = data.get("meal")
    skip_index = data.get("skip_index", 0)

    if not week or not day or not meal:
        return jsonify({"error": "Required fields: week, day, meal"}), 400

    if not re.match(r'^\d{4}-W\d{2}$', week):
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400

    # Load current meal plan to get planned meals with ingredients
    plan_file = MEAL_PLANS_PATH / f"{week}.md"
    planned_meals = []

    if plan_file.exists():
        content = plan_file.read_text(encoding="utf-8")
        year_num, week_num = int(week[:4]), int(week.split("W")[1])
        parsed = parse_meal_plan(content, year_num, week_num)

        for day_data in parsed:
            for meal_type in ("breakfast", "lunch", "snack", "dinner"):
                entry = day_data.get(meal_type)
                if entry is None or not entry.name:
                    continue
                # Flatten meal bundles to their sub-recipes first. Everything
                # downstream — the ingredient overlap here, and day_macro_gap's
                # per-recipe frontmatter lookup — resolves a name against
                # Recipes/, where a `[[Meal: X]]` bundle has no file. Left
                # unflattened, a planned meal contributed zero ingredients and
                # zero calories, so the suggester believed the day was emptier
                # than it was and steered every macro-aware suggestion wrong by a
                # whole meal.
                for flat in flatten_to_recipes([entry]):
                    recipe_file = OBSIDIAN_RECIPES_PATH / f"{flat.name}.md"
                    ingredients = []
                    if recipe_file.exists():
                        try:
                            rc = recipe_file.read_text(encoding="utf-8")
                            rp = parse_recipe_file(rc)
                            body_data = parse_recipe_body(rp["body"])
                            ingredients = [
                                ing["item"] for ing in body_data.get("ingredients", [])
                                if ing.get("item")
                            ]
                        except Exception:
                            pass

                    planned_meals.append({
                        "day": day_data["day"],
                        "meal": meal_type,
                        "name": flat.name,
                        "ingredients": ingredients,
                        "servings": flat.servings or 1,
                    })

    from lib.meal_suggester import suggest_meal, day_macro_gap
    from lib.macro_targets import load_macro_targets

    # The target day's remaining macro gap steers the suggestion toward the
    # user's daily protein/calorie targets. None (no My Macros.md) => the
    # suggester falls back to its ingredient-overlap behaviour unchanged.
    targets = load_macro_targets(paths.vault_root())
    macro_gap = day_macro_gap(planned_meals, day, targets, OBSIDIAN_RECIPES_PATH)

    result = suggest_meal(
        recipes_dir=OBSIDIAN_RECIPES_PATH,
        planned_meals=planned_meals,
        day=day,
        meal=meal,
        skip_index=skip_index,
        macro_gap=(macro_gap or {}).get("remaining") if macro_gap else None,
    )

    if result is None:
        return jsonify({"suggestion": None, "message": "No suggestions available",
                        "macro_context": macro_gap})

    # macro_context describes the day's target/current/remaining plus what this
    # suggestion would add — additive, so pre-macro clients keep working.
    if macro_gap and result.get("nutrition"):
        projected = {
            k: macro_gap["current"][k] + result["nutrition"].get(k, 0)
            for k in ("protein", "calories", "carbs", "fat")
        }
        macro_gap = {**macro_gap, "projected_with_suggestion": projected}

    return jsonify({"suggestion": result, "macro_context": macro_gap})


# ----- Add to Meal Plan (recipe button) -----

def _list_meal_names() -> list[str]:
    """Sorted meal names from vault/Meals/, used by the form."""
    return [m.name for m in meal_loader.list_meals()]


def _generate_week_options(weeks_ahead: int = 4) -> list[str]:
    today = date.today()
    weeks: list[str] = []
    for i in range(weeks_ahead):
        d = today + timedelta(days=7 * i)
        iso = d.isocalendar()
        weeks.append(f"{iso[0]}-W{iso[1]:02d}")
    return weeks


def _week_label(week_id: str) -> str:
    """A week as a human reads it, e.g. 'This week · Jun 22 - Jun 28'.

    Never raises — falls back to the raw id, so a malformed week can't turn a
    success message into an error page. In a `<select>` the id is the option's
    *value*; it used to be appended in parentheses here too, which just put the
    unreadable form back in front of the user.
    """
    try:
        return format_week_heading(week_id, with_year=False)
    except ValueError:
        return week_id


def _quick_plan_grid(recipe_display: str) -> str:
    """The next seven days by meal, one tap each, showing what is already there."""
    from html import escape
    from lib import window_view
    from lib.today import today

    start = today()
    planned: dict[tuple[str, str], list[str]] = {}
    try:
        payload = window_view.window_payload(start, paths.vault_root(), paths.recipes_dir())
        for d in payload["days"]:
            for m in d["meals"]:
                planned.setdefault((d["date"], m["meal"]), []).append(m["name"])
    except Exception as e:  # what is already planned is a hint; adding must still work
        print(f"Warning: plan grid could not read the week: {e}", file=sys.stderr)

    rows = []
    for i in range(7):
        d = start + timedelta(days=i)
        day = "Today" if i == 0 else "Tomorrow" if i == 1 else d.strftime("%A")
        cells = []
        for slot in SLOT_VOCAB:
            names = planned.get((d.isoformat(), slot), [])
            what = (f'<span class="has">{escape(", ".join(names))}</span>' if names
                    else '<span class="plus" aria-hidden="true">+</span>')
            label = f"{day} {slot}" + (f", already has {', '.join(names)}" if names else "")
            cells.append(f'<button class="pick" name="pick" value="{d.isoformat()} {slot}" '
                         f'aria-label="{escape(label)}"><span class="slot">{slot.title()}'
                         f'</span>{what}</button>')
        rows.append(f'<div class="day"><h3>{day} <small>{d.strftime("%b %-d")}</small></h3>'
                    f'<div class="slots">{"".join(cells)}</div></div>')
    return (f'<form method="POST" action="/add-to-meal-plan" class="quick">'
            f'<input type="hidden" name="recipe" value="{escape(recipe_display)}">'
            f'<input type="hidden" name="mode" value="direct">{"".join(rows)}</form>')


def _parse_pick(pick: str) -> tuple[str, str, str]:
    """'2026-12-17 dinner' -> (week, day name, slot). ValueError if it is neither."""
    raw, _, slot = pick.partition(" ")
    d = date.fromisoformat(raw)
    if slot not in SLOT_VOCAB:
        raise ValueError(f"not a meal: {slot!r}")
    return d.strftime("%G-W%V"), d.strftime("%A"), slot


_INVALID_MEAL_NAME_CHARS = ('/', ':', '\\')


def _validate_meal_name(name: str) -> str | None:
    """Return an error message if the name is invalid, else None."""
    name = name.strip()
    if not name:
        return "Meal name is required."
    if name.startswith('.'):
        return "Meal name can't start with a dot."
    for ch in _INVALID_MEAL_NAME_CHARS:
        if ch in name:
            return "Meal name can't contain / : or \\."
    return None


def _render_add_form(recipe_display: str, error: str | None = None) -> str:
    """Screen 1: the one-tap week, then the branch picker + conditional fields."""
    from html import escape
    weeks = _generate_week_options()
    days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    meals = ['Breakfast', 'Lunch', 'Snack', 'Dinner']
    meal_names = _list_meal_names()

    week_options = ''.join(f'<option value="{w}">{_week_label(w)}</option>' for w in weeks)
    day_options = ''.join(f'<option value="{d}">{d}</option>' for d in days)
    meal_options = ''.join(f'<option value="{m}">{m}</option>' for m in meals)
    meal_name_options = ''.join(f'<option value="{n}">{n}</option>' for n in meal_names)

    has_meals = bool(meal_names)
    existing_disabled = '' if has_meals else 'disabled'
    existing_label = 'Add to an existing meal' if has_meals else 'Add to an existing meal (none yet)'

    error_html = (
        f'<div class="error">{error}</div>' if error else ''
    )

    return _html_page("Add to Meal Plan", f'''
<h2>Plan it</h2>
<div class="recipe-name">{escape(recipe_display)}</div>
{error_html}
{_dislike_banner([recipe_display])}
{_quick_plan_grid(recipe_display)}
<details class="more"{' open' if error else ''}><summary>Another week, or part of a meal</summary>
<form method="POST" action="/add-to-meal-plan">
    <input type="hidden" name="recipe" value="{escape(recipe_display)}">

    <label class="branch"><input type="radio" name="mode" value="direct" checked onchange="toggleFields(this.value)">Schedule directly</label>
    <label class="branch {('disabled' if not has_meals else '')}"><input type="radio" name="mode" value="existing" {existing_disabled} onchange="toggleFields(this.value)">{existing_label}</label>
    <label class="branch"><input type="radio" name="mode" value="new" onchange="toggleFields(this.value)">Start a new meal</label>

    <div id="fields-direct" class="fields active">
        <label for="week">Week</label>
        <select name="week" id="week">{week_options}</select>
        <label for="day">Day</label>
        <select name="day" id="day">{day_options}</select>
        <label for="meal">Meal</label>
        <select name="meal" id="meal">{meal_options}</select>
    </div>

    <div id="fields-existing" class="fields">
        <label for="meal_name_existing">Meal</label>
        <select name="meal_name" id="meal_name_existing" form="ignored">{meal_name_options}</select>
    </div>

    <div id="fields-new" class="fields">
        <label for="meal_name_new">New meal name</label>
        <input type="text" name="meal_name" id="meal_name_new" placeholder="e.g. Salmon Dinner" form="ignored">
    </div>

    <button type="submit">Submit</button>
</form>
</details>

<script>
    function toggleFields(mode) {{
        ['direct', 'existing', 'new'].forEach(function(m) {{
            var el = document.getElementById('fields-' + m);
            if (!el) return;
            el.classList.toggle('active', m === mode);
            // Re-attach the active panel's name=meal_name input to the form,
            // and detach the inactive ones (so only one meal_name is posted).
            el.querySelectorAll('[form]').forEach(function(input) {{
                if (m === mode) input.removeAttribute('form');
                else input.setAttribute('form', 'ignored');
            }});
        }});
    }}
    // Sync on initial load (covers back-button restoration).
    document.addEventListener('DOMContentLoaded', function() {{
        var checked = document.querySelector('input[name="mode"]:checked');
        if (checked) toggleFields(checked.value);
    }});
</script>
''', extra_css='''
    body { max-width: 640px; padding: 1.5rem; }
    h2 { margin-top: 0; }
    .day h3 { margin: 1rem 0 0.35rem; font-size: 1rem; }
    .day small { color: var(--muted); font-weight: 400; }
    .slots { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0.5rem; }
    button.pick { margin: 0; padding: 0.5rem; min-height: 72px; font-size: 13px;
             font-weight: 400; background: var(--surface); color: var(--ink);
             border: 1px solid var(--line); display: flex; flex-direction: column;
             align-items: center; gap: 0.25rem; }
    .pick .slot { font-weight: 600; }
    .pick .plus { font-size: 22px; line-height: 1; color: var(--app-kitchenos); }
    .pick .has { color: var(--muted); font-size: 12px; overflow: hidden;
             display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
             overflow-wrap: anywhere; }
    .more { margin-top: 1.75rem; border-top: 1px solid var(--line); padding-top: 1rem; }
    .more summary { cursor: pointer; padding: 0.75rem 0; font-weight: 600; }
    .recipe-name { background: var(--raised); padding: 0.75rem;
                   border-radius: var(--radius-box); margin-bottom: 1.5rem;
                   font-weight: 600; }
    .error { background: var(--tint-alert); border: 1px solid var(--edge-alert);
             color: var(--alert); padding: 0.75rem;
             border-radius: var(--radius-box); margin-bottom: 1rem; }
    .branch { display: block; padding: 0.75rem; margin-bottom: 0.5rem;
              border: 1px solid var(--line); border-radius: var(--radius-box);
              cursor: pointer; background: var(--surface); }
    .branch input[type="radio"] { margin-right: 0.5rem; }
    .branch.disabled { opacity: 0.5; cursor: not-allowed; }
    .fields { display: none; margin-top: 1rem; }
    .fields.active { display: block; }
    label { display: block; font-weight: 600; margin-bottom: 0.25rem;
            margin-top: 1rem; }
    select, input[type="text"] { width: 100%; padding: 0.75rem; font-size: 16px;
             border: 1px solid var(--line); border-radius: var(--radius-box);
             background: var(--surface); color: var(--ink);
             -webkit-appearance: none; box-sizing: border-box; }
    button { width: 100%; padding: 1rem; font-size: 18px; font-weight: 600;
             background: var(--app-kitchenos); color: var(--text-on-accent);
             border: none; border-radius: var(--radius-box);
             margin-top: 1.5rem; cursor: pointer; }
    button:active { opacity: 0.85; }
''')


def _planned_page(what: str, week: str, cook_date: str, slot: str, *,
                  note: str, undo: str, warning: str = '') -> str:
    """Confirmation after planning. ``note``: the vault note to return to; ``undo``: the
    API path whose DELETE takes this one addition back."""
    from html import escape
    from urllib.parse import quote
    d = date.fromisoformat(cook_date)
    when = f"{d.strftime('%A')} {slot}, {d.strftime('%b %-d')}"
    return _html_page("KitchenOS", f'''
<div class="card ok" id="done" role="status"><strong>Added!</strong><br>
{escape(what)} &rarr; {when}</div>
{warning}
<p><button id="undo" data-path="{escape(undo)}">Undo</button></p>
<p><a class="btn" href="obsidian://open?vault={quote(VAULT_NAME)}&file={quote(note, safe='')}">Back to Obsidian</a></p>
<p><a href="/meal-planner?week={week}">Open the planner</a></p>
<script>
document.getElementById('undo').addEventListener('click', async (e) => {{
    const button = e.currentTarget, done = document.getElementById('done');
    button.disabled = true;
    try {{
        const r = await fetch(button.dataset.path, {{method: 'DELETE'}});
        if (!r.ok) throw new Error(r.status);
        done.textContent = 'Removed from the plan.';
        button.remove();
    }} catch (_) {{
        button.disabled = false;
        button.textContent = 'Undo did not work. Try again';
    }}
}});
</script>
''', extra_css='''
    #undo { padding: 0.75rem 1.5rem; font-size: 16px; border-radius: var(--radius-box);
            border: 1px solid var(--line); background: var(--surface); color: var(--ink); }
''')


def _render_schedule_prompt(recipe: str, meal_name: str, action: str, info: str | None = None) -> str:
    """Screen 2 — hybrid optional schedule prompt after meal save."""
    from urllib.parse import quote
    weeks = _generate_week_options()
    days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    meals = ['Breakfast', 'Lunch', 'Snack', 'Dinner']
    week_options = ''.join(f'<option value="{w}">{_week_label(w)}</option>' for w in weeks)
    day_options = ''.join(f'<option value="{d}">{d}</option>' for d in days)
    meal_options = ''.join(f'<option value="{m}">{m}</option>' for m in meals)
    encoded_meal = quote(f"Meals/{meal_name}", safe='')

    if action == 'created':
        banner = f'Created meal &ldquo;{meal_name}&rdquo; with {recipe}.'
    elif action == 'added':
        banner = f'Added {recipe} to &ldquo;{meal_name}&rdquo;.'
    else:
        banner = f'Saved &ldquo;{meal_name}&rdquo;.'

    info_html = f'<div class="info">{info}</div>' if info else ''

    return _html_page("Schedule Meal", f'''
<div class="card ok"><strong>&#10003;</strong> {banner}</div>
{info_html}
<h3>Schedule it now? <span style="font-weight:400;color:var(--muted);">(optional)</span></h3>
<form method="POST" action="/add-to-meal-plan">
    <input type="hidden" name="recipe" value="{recipe}">
    <input type="hidden" name="mode" value="schedule_meal">
    <input type="hidden" name="meal_name" value="{meal_name}">
    <label for="week">Week</label>
    <select name="week" id="week">{week_options}</select>
    <label for="day">Day</label>
    <select name="day" id="day">{day_options}</select>
    <label for="meal">Slot</label>
    <select name="meal" id="meal">{meal_options}</select>
    <button type="submit">Schedule meal</button>
</form>
<a class="skip" href="obsidian://open?vault={VAULT_NAME}&file={encoded_meal}">Skip &mdash; open in Obsidian</a>
''', extra_css='''
    body { max-width: 480px; padding: 1.5rem; }
    .info { background: var(--tint-accent); border: 1px solid var(--edge-accent);
            color: var(--app-kitchenos); padding: 0.5rem 0.75rem;
            border-radius: var(--radius-box); margin-bottom: 1rem;
            font-size: 14px; }
    h3 { margin-top: 0.5rem; }
    label { display: block; font-weight: 600; margin-bottom: 0.25rem;
            margin-top: 1rem; }
    select { width: 100%; padding: 0.75rem; font-size: 16px;
             border: 1px solid var(--line); border-radius: var(--radius-box);
             background: var(--surface); color: var(--ink);
             -webkit-appearance: none; }
    button { width: 100%; padding: 1rem; font-size: 18px; font-weight: 600;
             background: var(--app-kitchenos); color: var(--text-on-accent);
             border: none; border-radius: var(--radius-box);
             margin-top: 1.5rem; cursor: pointer; }
    .skip { display: block; text-align: center; margin-top: 1rem;
            color: var(--muted); }
''')


def _schedule_meal_bundle(meal_name: str, week: str, day: str, meal: str):
    """Put a composite plate on a week from Obsidian's "Add to Meal Plan" button.

    This used to write `[[Meal: X]]` straight into the plan file with none of the
    ledger's guards — the same failure `_schedule_recipe_directly` records for
    plain recipes, left in place on the meal branch. On a week that already has
    cooks the next `week_view.write_week_markdown` erases the token, and
    `_import_legacy_if_first_write` skips weeks that already have cooks, so it
    was never picked up either. The plate vanished with no error on any surface.

    It now creates a bundle — the same act the sidebar drop performs.
    """
    from lib import meal_bundle, serving_ledger

    try:
        parts = week.split('-W')
        year = int(parts[0])
        week_num = int(parts[1])
    except (ValueError, IndexError):
        return error_page(f"Error: Invalid week format: {week}"), 400

    # `date` is the imported datetime class at module scope — don't shadow it.
    try:
        weekday = _WEEKDAYS.index((day or "").strip().lower())
        cook_date = date.fromisocalendar(year, week_num, weekday + 1).isoformat()
    except (ValueError, IndexError):
        return error_page(f"Error: Invalid day: {day}"), 400

    # The Obsidian form posts title-cased slots ("Dinner"); the ledger's `meal`
    # is a lowercase enum.
    slot = (meal or "").strip().lower()
    if slot not in serving_ledger.MEALS:
        return error_page(f"Error: Invalid meal slot: {meal}"), 400

    _import_legacy_if_first_write(week, _iso_week_of(cook_date))
    try:
        bundle = meal_bundle.place_meal(meal_name, week, cook_date, slot)
    except ValueError as exc:
        status = 404 if "not found" in str(exc) else 400
        return error_page(f"Error: {exc}"), status
    _regen_weeks(bundle["week"], _iso_week_of(cook_date))
    _sync_cook_history(*[c["recipe"] for c in bundle["cooks"]])
    # Unchanged confirmation copy: from the user's side this is still "the plate
    # is on Tuesday dinner".
    return _planned_page(
        meal_name, week, cook_date, slot, note=f"Meals/{meal_name}",
        undo=f"/api/bundles/{bundle['bundle_id']}",
        warning=_dislike_banner(dict.fromkeys(c["recipe"] for c in bundle["cooks"])))


#: Monday-first, matching ISO weekday numbering and the planner's grid.
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
             "friday", "saturday", "sunday"]


def _schedule_recipe_directly(recipe: str, week: str, day: str, meal: str):
    """Put a recipe on a week from Obsidian's "Add to Meal Plan" button.

    This used to write a `[[wikilink]]` straight into the plan file, with none
    of the guards the PUT has. On a week that already has cooks, the file is
    regenerated from the ledger by the next chip drag — so the wikilink was
    erased — and `_import_legacy_if_first_write` skips weeks that already have
    cooks, so it was never picked up either. The recipe disappeared with no
    error on any surface.

    It now creates a ledger cook, the same act the sidebar drop and the
    suggester perform, so all three end in one place. The legacy import still
    runs first, so a hand-edited week is converted (and backed up) rather than
    clobbered.
    """
    from lib import serving_ledger, week_view

    try:
        parts = week.split('-W')
        year = int(parts[0])
        week_num = int(parts[1])
    except (ValueError, IndexError):
        return error_page(f"Error: Invalid week format: {week}"), 400

    # `date` is the imported datetime class at module scope — don't shadow it.
    try:
        weekday = _WEEKDAYS.index((day or "").strip().lower())
        cook_date = date.fromisocalendar(year, week_num, weekday + 1).isoformat()
    except (ValueError, IndexError):
        return error_page(f"Error: Invalid day: {day}"), 400

    # The Obsidian form posts title-cased slots ("Dinner"), matching the
    # markdown headings the old wikilink path wrote into. The ledger's `meal`
    # is a lowercase enum, so normalise rather than 500 on the user's own form.
    slot = (meal or "").strip().lower()
    if slot not in serving_ledger.MEALS:
        return error_page(f"Error: Invalid meal slot: {meal}"), 400

    # The Obsidian button passes the *filename*; the ledger keys on the name.
    recipe_name = recipe[:-3] if recipe.endswith('.md') else recipe

    _import_legacy_if_first_write(week, _iso_week_of(cook_date))
    cook = serving_ledger.create_cook(
        recipe=recipe_name, week=week, scale=1.0,
        servings_produced=week_view.recipe_base_servings(recipe_name),
        date=cook_date, meal=slot, initial_placement_count=1.0)
    _regen_weeks(cook["week"], _iso_week_of(cook_date))
    _sync_cook_history(cook["recipe"])
    return _planned_page(recipe_name, week, cook_date, slot, note=f"Recipes/{recipe_name}",
                         undo=f"/api/cooks/{cook['id']}",
                         warning=_dislike_banner([recipe_name]))


@app.route('/add-to-meal-plan', methods=['GET'])
def add_to_meal_plan_form():
    """Screen 1 — branch picker."""
    from urllib.parse import unquote
    recipe = request.args.get('recipe')
    if not recipe:
        return error_page("Error: recipe parameter required"), 400
    recipe_display = unquote(recipe).replace('.md', '')
    return _render_add_form(recipe_display)


@app.route('/add-to-meal-plan', methods=['POST'])
def add_to_meal_plan():
    """Branches on `mode`. Modes: direct, existing, new, schedule_meal."""
    recipe = request.form.get('recipe')
    mode = request.form.get('mode', 'direct')

    if not recipe:
        return error_page("Error: recipe parameter required"), 400

    if mode == 'direct':
        week = request.form.get('week')
        day = request.form.get('day')
        meal = request.form.get('meal')
        if pick := request.form.get('pick'):
            try:
                week, day, meal = _parse_pick(pick)
            except ValueError:
                return error_page("Error: that day or meal is not valid"), 400
        if not all([week, day, meal]):
            return error_page("Error: recipe, week, day, and meal are all required"), 400
        return _schedule_recipe_directly(recipe, week, day, meal)

    if mode == 'existing':
        meal_name = (request.form.get('meal_name') or '').strip()
        if not meal_name:
            recipe_display = recipe.replace('.md', '')
            return _render_add_form(recipe_display, error="Pick a meal."), 400
        meal = meal_loader.load_meal(meal_name)
        if meal is None:
            recipe_display = recipe.replace('.md', '')
            return _render_add_form(recipe_display, error=f'Meal not found: "{meal_name}".'), 404
        already_present = any(s.recipe == recipe for s in meal.sub_recipes)
        meal_loader.append_sub_recipe(meal, recipe_name=recipe)
        meal_loader.save_meal(meal)
        info = f'{recipe} is already in this meal.' if already_present else None
        return _render_schedule_prompt(recipe, meal_name, action='added', info=info)

    if mode == 'new':
        meal_name = (request.form.get('meal_name') or '').strip()
        recipe_display = recipe.replace('.md', '')
        err = _validate_meal_name(meal_name)
        if err:
            return _render_add_form(recipe_display, error=err), 400
        if meal_loader.load_meal(meal_name) is not None:
            return _render_add_form(
                recipe_display,
                error=f'A meal called "{meal_name}" already exists.'
            ), 409
        meal = meal_loader.Meal(
            name=meal_name,
            sub_recipes=[meal_loader.SubRecipe(recipe=recipe, servings=1)],
        )
        meal_loader.save_meal(meal)
        return _render_schedule_prompt(recipe, meal_name, action='created')

    if mode == 'schedule_meal':
        meal_name = (request.form.get('meal_name') or '').strip()
        week = request.form.get('week')
        day = request.form.get('day')
        meal = request.form.get('meal')
        if not all([meal_name, week, day, meal]):
            return error_page("Error: meal_name, week, day, and meal are all required"), 400
        return _schedule_meal_bundle(meal_name, week, day, meal)

    return error_page(f"Unknown mode: {mode}"), 400


def _board_start() -> str | None:
    """The day board's first row, or None for today.

    ``?start=`` names it. An old ``?week=`` link opens on today when today is
    in that week, and on that week's Monday otherwise. Anything unreadable
    falls back to today rather than an error page.
    """
    from lib import window_view
    from lib.today import today

    raw_start = request.args.get('start')
    if raw_start:
        try:
            return window_view.parse_start(raw_start).isoformat()
        except ValueError:
            return None
    week = _current_week(request.args.get('week')) if request.args.get('week') else None
    if not week:
        return None
    monday = date.fromisocalendar(int(week[:4]), int(week[6:]), 1)
    if monday <= today() <= monday + timedelta(days=6):
        return None
    return monday.isoformat()


@app.route('/meal-planner', methods=['GET'])
def meal_planner():
    """Serve the planner: the day board for ``?view=board``, else the grid.

    A read-only Siri viewing session always gets the grid page, which is the
    one that knows how to disable its controls.
    """
    if request.args.get('view') == 'board' and not _browser_view_config()['readOnly']:
        html = _serve_page('day_board.html', [
            ('/*KO_BOARD*/{"start": null}', json.dumps({"start": _board_start()}))])
        return html, 200, {'Content-Type': 'text/html'}
    html = _serve_page('meal_planner.html', [('vault=KitchenOS', f'vault={VAULT_NAME}')])
    return html, 200, {'Content-Type': 'text/html'}


def _current_week(explicit: str | None = None) -> str | None:
    """The requested week, or the current ISO week. None if malformed."""
    if explicit:
        try:
            # A real ISO week, not just the shape: 2026-W00 would make every
            # command on the page a 400.
            return parse_iso_week(explicit)
        except ValueError:
            return None
    from lib.today import today
    iso = today().isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"


def _render_note_page(subdir: str, week: str, title: str, empty_html: str,
                      screen: str = "other", lead_html: str = "") -> str:
    """Serve one generated vault note as a phone-readable page.

    These two routes used to 302 to ``obsidian://open?vault=…``, which from a
    phone browser dead-ends or ejects you into another app — so the week's plan
    and its shopping list, the output of the workflow this project is built
    around, could not be read on a phone at all. The Obsidian link is kept as a
    footer for desktop use rather than being the only way in.
    """
    from lib import note_view

    path = paths.vault_root() / subdir / f"{week}.md"
    body = empty_html
    if path.exists():
        content = path.read_text(encoding='utf-8')
        row_sources = None
        if screen == 'shopping':
            # Which recipe each row is for. Decoration only: never let it
            # cost the page.
            try:
                from lib.shopping_list_generator import recipe_sources_for_week
                from lib.shopping_note import row_recipe_sources
                row_sources = row_recipe_sources(content, recipe_sources_for_week(week))
            except Exception:
                app.logger.exception("recipe sources failed for %s", week)
        body = note_view.render(content, week=week, row_sources=row_sources)
    encoded = quote(f"{subdir}/{week}", safe='')
    obsidian = (f'<a href="obsidian://open?vault={paths.vault_root().name}'
                f'&file={encoded}">Open in Obsidian ›</a>')
    return _serve_page('note_view.html', [
        ('<!--TITLE-->', title),
        ('<!--SUB-->', format_week_heading(week)),
        ('<!--BODY-->', lead_html + body),
        ('<!--OBSIDIAN-->', obsidian),
        ('/*KO_CONTEXT*/{"screen": "other"}',
         json.dumps({"screen": screen, "week": week} if screen != "other"
                    else {"screen": "other"}).replace('<', '\\u003c')),
    ])


def _current_meal_plan_window(raw_start: str):
    """The meal plan for the seven days from ``raw_start``, one dated section a day."""
    from lib import plan_week, window_view
    start, bad = _window_start_or_error(raw_start)
    if bad:
        return bad
    payload = window_view.window_payload(start, paths.vault_root(), _resolve_recipes_dir())
    sections = "".join(
        f'<section data-date="{escape(day["date"])}">'
        f'{window_view.window_day_html(day)}</section>'
        for day in payload["days"])
    nav = plan_week.window_nav_html(start, '', payload["label"], path='/current/meal-plan')
    html = _serve_page('note_view.html', [
        ('<!--TITLE-->', 'Meal plan'),
        ('<!--SUB-->', str(escape(payload["label"]))),
        ('<!--BODY-->', nav + sections),
        ('<!--OBSIDIAN-->', ''),
    ])
    return html, 200, {'Content-Type': 'text/html'}


@app.route('/current/meal-plan', methods=['GET'])
def current_meal_plan_page():
    """This week's meal plan, rendered for a phone.

    ``?start=`` (YYYY-MM-DD or ``today``) shows the seven-day window instead.
    """
    raw_start = request.args.get('start')
    if raw_start is not None:
        return _current_meal_plan_window(raw_start)
    week = _current_week(request.args.get('week'))
    if not week:
        return error_page("Invalid week format (expected YYYY-WNN)"), 400
    empty = ('<p class="empty">No plan for this week yet.</p>'
             '<p><a class="gen" href="/plan-week?week=' + week + '">'
             'Plan this week ›</a></p>')
    window_link = ("<div class='weeknav'>"
                   "<a href='/current/meal-plan?start=today'>Next 7 days</a></div>")
    return _render_note_page('Meal Plans', week, 'Meal plan', empty,
                             lead_html=window_link), 200, \
        {'Content-Type': 'text/html'}


def _current_living_shopping_list(raw_start):
    """The living list page: ``Shopping Lists/Next 7 Days.md``, always from today.

    A GET never writes. A stale note is shown as it is, flagged for the page's
    script, which asks for one rebuild through ``/generate-shopping-list``.
    """
    from datetime import date as _d
    from lib import note_view
    from lib.living_list import living_meta
    from lib.shopping_note import parse_document
    from lib.today import today

    start, bad = _window_start_or_error(raw_start)
    if bad:
        return bad
    now = today()
    if start != now:
        return error_page("The living list always starts today."), 400

    path = shopping_list_path(paths.shopping_lists_dir(), ROLLING)
    window_start = None
    body = ('<p class="empty">No list for the next 7 days yet.</p>'
            f'<button class="gen" data-week="{ROLLING}">Build the list</button>')
    stale = False
    stale_line = ''
    obsidian = ''
    try:
        if path.is_file():
            raw = path.read_bytes()
            try:
                text = raw.decode('utf-8')
                damaged = False
            except UnicodeDecodeError:
                # Not UTF-8: show what decodes and let the one rebuild repair
                # it (the rebuild sets the raw bytes aside first).
                text = raw.decode('utf-8', 'replace')
                damaged = True
            try:
                window_start = living_meta(parse_document(text))["window_start"]
            except RuntimeError:
                # A hand edit the strict parser refuses (a duplicated row id, a
                # broken marker). The renderer is text-based, so the note still
                # shows; the page's one rebuild salvages it. Nothing is written.
                damaged = True
            stale = damaged or window_start != now.isoformat()
            body = note_view.render(text)
            if stale:
                built = (f"Built for {_d.fromisoformat(window_start).strftime('%b %-d')}."
                         if window_start else "Built for an earlier day.")
                what = ("This list needs repairing and is being rebuilt…" if damaged
                        else "Updating the list…")
                stale_line = (f'<p class="msg" id="stale-note" role="status">{escape(built)} '
                              f'{what}</p>')
            encoded = quote(f"Shopping Lists/{path.stem}", safe='')
            obsidian = (f'<a href="obsidian://open?vault={paths.vault_root().name}'
                        f'&file={encoded}">Open in Obsidian ›</a>')
    except (OSError, UnicodeError, ValueError):
        app.logger.exception("living shopping list unreadable")
        return error_page("The next-7-days list could not be read."), 503

    label = _living_window_fields(window_start)["label"] if stale else \
        _living_window_fields(now.isoformat())["label"]
    nav = "<div class='weeknav'><a href='/current/shopping-list'>Whole week</a></div>"
    wrapped = (f'<div id="living" data-list="{ROLLING}" data-today="{now.isoformat()}" '
               f'data-window-start="{escape(window_start or "")}" '
               f'data-stale="{"true" if stale else "false"}">'
               f'{nav}{stale_line}{body}</div>')
    html = _serve_page('note_view.html', [
        ('<!--TITLE-->', 'Next 7 days'),
        ('<!--SUB-->', str(escape(label))),
        ('<!--BODY-->', wrapped),
        ('<!--OBSIDIAN-->', obsidian),
        # No week: the key is not an ISO week, and no command acts on it.
        ('/*KO_CONTEXT*/{"screen": "other"}', '{"screen": "shopping"}'),
    ])
    return html, 200, {'Content-Type': 'text/html'}


@app.route('/current/shopping-list', methods=['GET'])
def current_shopping_list_page():
    """This week's shopping list, rendered for a phone — and generatable from it.

    The only trigger for generating a list was an Obsidian ``kitchenos://``
    button backed by a macOS helper app that no longer exists, so this gives the
    workflow its first trigger that works from the device you shop with.

    ``?start=today`` shows the living next-7-days list instead.
    """
    raw_start = request.args.get('start')
    if raw_start is not None:
        return _current_living_shopping_list(raw_start)
    week = _current_week(request.args.get('week'))
    if not week:
        return error_page("Invalid week format (expected YYYY-WNN)"), 400
    empty = ('<p class="empty">No shopping list for this week yet.</p>'
             f'<button class="gen" data-week="{week}">Generate shopping list</button>')
    window_link = ("<div class='weeknav'>"
                   "<a href='/current/shopping-list?start=today'>Next 7 days</a></div>")
    return _render_note_page('Shopping Lists', week, 'Shopping list', empty,
                             screen="shopping", lead_html=window_link), 200, \
        {'Content-Type': 'text/html'}


# ----- Meals (composite recipe bundles) -----

def _meal_to_json(meal, macro_cache=None):
    """Serialize a meal, with its macros rolled up from its sub-recipes.

    ``nutrition`` is derived on every read (see lib/meal_nutrition.py) — never
    stored, because per-recipe macros get re-derived by backfill_nutrition.py and
    a stored rollup would go stale invisibly. Pass ``macro_cache`` when
    serializing many meals so shared sub-recipes are read from disk once.
    """
    return {
        "name": meal.name,
        "description": meal.description,
        "tags": list(meal.tags),
        "slot": meal.slot,
        "sub_recipes": [
            {"recipe": s.recipe, "servings": s.servings} for s in meal.sub_recipes
        ],
        "nutrition": meal_nutrition(meal, OBSIDIAN_RECIPES_PATH, macro_cache=macro_cache),
    }


def _parse_sub_recipes(raw):
    """Coerce a client's sub_recipes payload to SubRecipes, or return an error string.

    Strict where ``meal_loader`` is forgiving: a file on disk with a garbage
    ``servings`` normalises quietly (a raise there would make the meal vanish),
    but a *client* sending one should hear about it.
    """
    parsed = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("recipe"):
            continue
        # `raw or 1.0` would be wrong here: 0 is falsy, and 0 is exactly the
        # value this is supposed to reject.
        raw = entry.get("servings")
        if raw is None:
            raw = 1.0
        try:
            servings = float(raw)
        except (TypeError, ValueError):
            return None, f"servings must be a number (got {raw!r})"
        if not math.isfinite(servings) or servings <= 0:
            return None, f"servings must be greater than 0 (got {raw!r})"
        parsed.append(meal_loader.SubRecipe(recipe=str(entry["recipe"]), servings=servings))
    return parsed, None


def _parse_slot(data, default=meal_loader.DEFAULT_SLOT):
    """Validate an optional ``slot`` from a client payload, or return an error string."""
    if "slot" not in data or data.get("slot") is None:
        return default, None
    slot = str(data["slot"]).strip().lower()
    if slot not in SLOT_VOCAB:
        return None, ("slot must be one of "
                      f"{', '.join(SLOT_VOCAB)} (got {data['slot']!r})")
    return slot, None


@app.route('/api/meals', methods=['GET'])
@require_token
def api_meals_list():
    # One cache across the whole list: meals share sub-recipes, and each rollup
    # otherwise re-reads the same recipe frontmatter.
    macro_cache: dict = {}
    return jsonify({"meals": [
        _meal_to_json(m, macro_cache=macro_cache) for m in meal_loader.list_meals()
    ]})


@app.route('/api/meals', methods=['POST'])
@require_token
def api_meals_create():
    data = request.get_json(force=True, silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name required"}), 400
    if meal_loader.load_meal(name) is not None:
        return jsonify({"error": f"meal '{name}' already exists"}), 409
    sub_recipes = data.get("sub_recipes") or []
    if not isinstance(sub_recipes, list) or not sub_recipes:
        return jsonify({"error": "sub_recipes must be a non-empty list"}), 400
    parsed_subs, err = _parse_sub_recipes(sub_recipes)
    if err:
        return jsonify({"error": err}), 400
    if not parsed_subs:
        return jsonify({"error": "every sub_recipes entry must include a 'recipe' key"}), 400
    slot, err = _parse_slot(data)
    if err:
        return jsonify({"error": err}), 400
    meal = meal_loader.Meal(
        name=name,
        description=data.get("description", ""),
        tags=list(data.get("tags") or []),
        sub_recipes=parsed_subs,
        body=data.get("body", ""),
        slot=slot,
    )
    meal_loader.save_meal(meal)
    return jsonify(_meal_to_json(meal)), 201


@app.route('/api/meals/<name>', methods=['GET'])
@require_token
def api_meals_get(name):
    meal = meal_loader.load_meal(name)
    if meal is None:
        return jsonify({"error": f"meal '{name}' not found"}), 404
    return jsonify(_meal_to_json(meal))


@app.route('/api/meals/<name>', methods=['PUT'])
@require_token
def api_meals_update(name):
    existing = meal_loader.load_meal(name)
    if existing is None:
        return jsonify({"error": f"meal '{name}' not found"}), 404
    data = request.get_json(force=True, silent=True) or {}
    new_name = (data.get("name") or name).strip()

    # Validate everything *before* the rename deletes the old file. A 400 raised
    # after the delete would take the meal with it — and there are more ways to
    # 400 now (non-positive servings, unknown slot) than when this was written.
    sub_recipes = data.get("sub_recipes")
    if sub_recipes is None:
        sub_records = existing.sub_recipes
    elif isinstance(sub_recipes, list) and sub_recipes:
        sub_records, err = _parse_sub_recipes(sub_recipes)
        if err:
            return jsonify({"error": err}), 400
        if not sub_records:
            return jsonify({"error": "every sub_recipes entry must include a 'recipe' key"}), 400
    else:
        return jsonify({"error": "sub_recipes must be a non-empty list"}), 400
    slot, err = _parse_slot(data, default=existing.slot)
    if err:
        return jsonify({"error": err}), 400

    if new_name != name:
        # rename: write new file, delete old
        meal_loader.delete_meal(name)
    meal = meal_loader.Meal(
        name=new_name,
        description=data.get("description", existing.description),
        tags=list(data.get("tags") if data.get("tags") is not None else existing.tags),
        sub_recipes=sub_records,
        body=data.get("body", existing.body),
        slot=slot,
    )
    meal_loader.save_meal(meal)
    return jsonify(_meal_to_json(meal))


@app.route('/api/meals/<name>', methods=['DELETE'])
@require_token
def api_meals_delete(name):
    if not meal_loader.delete_meal(name):
        return jsonify({"error": f"meal '{name}' not found"}), 404
    return jsonify({"status": "deleted", "name": name})


@app.route('/api/macro-targets', methods=['GET'])
def api_macro_targets():
    """Daily macro targets plus how they split across the four meal slots.

    ``daily`` is null when there's no My Macros.md — clients should then show no
    reference line rather than inventing one. ``slot_shares_normalized`` is true
    when the file's own share numbers didn't sum to 1.0 and were rescaled, so the
    UI can say so instead of quietly reinterpreting them.
    """
    from lib.macro_targets import load_macro_targets, load_slot_shares

    vault = paths.vault_root()
    targets = load_macro_targets(vault)
    slot_shares = load_slot_shares(vault)
    return jsonify({
        "daily": None if targets is None else {
            "calories": targets.calories,
            "protein": targets.protein,
            "carbs": targets.carbs,
            "fat": targets.fat,
        },
        "slot_shares": slot_shares.shares,
        "slot_shares_normalized": slot_shares.normalized,
    })


# ----- Pantry inventory -----

@app.route('/api/pantry', methods=['GET'])
def api_pantry_get():
    return jsonify({"items": pantry_module.load_pantry()})


@app.route('/api/pantry', methods=['PUT'])
def api_pantry_put():
    data = request.get_json(force=True, silent=True) or {}
    items = data.get("items")
    if not isinstance(items, list):
        return jsonify({"error": "items must be a list"}), 400
    pantry_module.save_pantry(items)
    return jsonify({"status": "saved", "count": len(items)})


# ----- Saved native source views (never infer or spend inventory) -----

def _saved_shopping_payload(week):
    from lib.shopping_note import read_shopping_note
    document = read_shopping_note(week)
    payload = {"week": week, "content_hash": document.content_hash,
               "rows": [{"id": row.id, "text": row.text, "completed": row.completed,
                         "tag": row.tag,
                         "issue": document.issues.get(row.id) or ("identity_missing" if not row.id else None)}
                        for row in document.rows]}
    if week == ROLLING:
        from lib.living_list import living_meta
        payload.update(_living_window_fields(living_meta(document)["window_start"]))
    return payload


def _living_window_fields(window_start):
    """``window_start`` and the label of the window that started then; ``stale``
    says it is not today's window. A note with no start date is stale."""
    from datetime import date as _d
    from lib.print_week import format_window_label, window_dates
    from lib.today import today

    now = today()
    start = _d.fromisoformat(window_start) if window_start else None
    return {"window_start": window_start,
            "label": format_window_label(window_dates(start or now)),
            "stale": start != now}


def _no_saved_list_message(key):
    if key == "rolling":
        return "the next-7-days list has not been built yet"
    return "No saved shopping list for this week"


@app.route('/api/shopping-list/saved/<week>', methods=['GET'])
@require_token
def api_saved_shopping_get(week):
    from lib.apple_integration.models import RevisionConflict
    try:
        return jsonify(_saved_shopping_payload(parse_list_key(week)))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except FileNotFoundError:
        return jsonify(error=_no_saved_list_message(week)), 404
    except RevisionConflict as exc:
        return jsonify(error=str(exc)), 409
    except (OSError, UnicodeError):
        return jsonify(error="Saved shopping list is unavailable"), 503


@app.route('/api/shopping-list/saved/<week>/completion', methods=['POST'])
@require_token
def api_saved_shopping_completion(week):
    from uuid import UUID
    from lib import paths
    from lib.shopping_note import set_completed
    from lib.note_mutation import mutate_note
    from lib.apple_integration.models import RevisionConflict
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'row_id', 'completed', 'expected_hash', 'operation_id'}:
        return jsonify(error="row_id, completed, expected_hash and operation_id required"), 400
    try:
        week = parse_list_key(week)
        if (type(data['completed']) is not bool or not isinstance(data['row_id'], str)
                or not re.fullmatch(r'(gen|manual):[A-Za-z0-9_-]{1,64}', data['row_id'])
                or not isinstance(data['expected_hash'], str)
                or not re.fullmatch(r'[a-f0-9]{64}', data['expected_hash'])
                or not isinstance(data['operation_id'], str)):
            raise ValueError('Invalid saved shopping update')
        operation = str(UUID(data['operation_id']))
        path = shopping_list_path(paths.shopping_lists_dir(), week)
        if not path.is_file():
            return jsonify(error=_no_saved_list_message(week)), 404
        mutate_note(path, data['expected_hash'],
                    lambda text: set_completed(text, data['row_id'], data['completed']), operation)
        return jsonify(_saved_shopping_payload(week))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except RevisionConflict as exc:
        return jsonify(error=str(exc)), 409
    except (OSError, UnicodeError):
        return jsonify(error="Saved shopping list is unavailable"), 503


@app.route('/api/shopping-list/saved/<week>/items', methods=['POST'])
@require_token
def api_saved_shopping_add_item(week):
    """Add one one-off (manual) item to the week's saved shopping list.

    Body: ``{"text": "paper towels"}``. Creates the week's note when none is
    saved yet. Never regenerates: generated rows, checked state and inventory
    match bullets are untouched.
    """
    from lib.apple_integration.models import RevisionConflict
    from lib.shopping_note import add_manual_item
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'text'} or not isinstance(data['text'], str):
        return jsonify(error="text required"), 400
    try:
        week = parse_list_key(week)
        row = add_manual_item(week, data['text'])
        payload = _saved_shopping_payload(week)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except RevisionConflict as exc:
        return jsonify(error=str(exc)), 409
    except (OSError, UnicodeError):
        return jsonify(error="Saved shopping list is unavailable"), 503
    return jsonify({**payload, "added": {"id": row.id, "text": row.text}})


@app.route('/api/tasks/<week>/saved', methods=['GET'])
@require_token
def api_saved_tasks_get(week):
    from lib.apple_integration import prep
    from lib.apple_integration.models import SourceUnavailable, RevisionConflict
    try:
        week = parse_iso_week(week)
        payload, _ = prep._read(week)
        return jsonify(payload)
    except FileNotFoundError:
        return jsonify(error="No saved prep tasks for this week"), 404
    except (SourceUnavailable, RevisionConflict):
        return jsonify(error="Saved prep tasks need an explicit refresh in KitchenOS"), 409
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except (OSError, UnicodeError):
        return jsonify(error="Saved prep tasks are unavailable"), 503


# ----- Pantry-aware shopping list flow -----

@app.route('/api/shopping-list/preview', methods=['POST'])
def api_shopping_list_preview():
    data = request.get_json(force=True, silent=True) or {}
    week = data.get("week")
    try:
        week = ROLLING if week == ROLLING else parse_iso_week(week)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    from lib.par_staples import below_par
    pantry = pantry_module.load_pantry()
    use_pantry = data.get("use_pantry", True)
    if week == ROLLING:
        from lib import shopping_list_generator as generator
        from lib.print_week import window_dates
        from lib.today import today
        result = generator.generate_shopping_list_for_dates(
            window_dates(today()), pantry if use_pantry else None)
    else:
        result = generate_shopping_list(week, pantry=pantry if use_pantry else None)
    if use_pantry and isinstance(result, dict):
        # What a save would add as "fallback" rows; preview never writes.
        try:
            result["fallback_items"] = [
                {"name": s["name"], "text": s["text"], "on_hand": s["on_hand"],
                 "par": s["quantity"], "unit": s["unit"]}
                for s in below_par(pantry)]
        except Exception:
            app.logger.exception("Par staples unavailable for preview")
    if week == ROLLING and isinstance(result, dict):
        fields = _living_window_fields(today().isoformat())
        result["window_start"], result["label"] = fields["window_start"], fields["label"]
    return jsonify(result)


@app.route('/api/shopping-list/confirm', methods=['POST'])
@require_token
def api_shopping_list_confirm():
    data = request.get_json(force=True, silent=True) or {}
    week = data.get("week")
    if week == ROLLING:
        return jsonify({"error": (
            "The next-7-days list can't be confirmed yet; "
            "a later release adds buying from it.")}), 400
    items = data.get("items_to_buy")
    # A client that omits the key (the iOS app) gets the freshly generated
    # sections; the planner sends its own list and keeps it.
    has_matches_key = "inventory_matches" in data
    inventory_matches = data.get("inventory_matches") or []
    decisions = data.get("decisions") or []
    if not isinstance(items, list):
        return jsonify({"error": "week and items_to_buy required"}), 400
    if not isinstance(inventory_matches, list):
        return jsonify({"error": "inventory_matches must be a list"}), 400

    try:
        week = parse_iso_week(week)
        out_path = shopping_list_path(SHOPPING_LISTS_PATH, week)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    from lib.shopping_note import save_shopping_note
    from lib.apple_integration.models import RevisionConflict
    # Structured demand assigns generated IDs before rendering. A selection
    # without matching generation evidence is a distinct manual row.
    generated = generate_shopping_list(week, pantry=pantry_module.load_pantry())
    lines = generated.get('lines', []) if generated.get('success') else []
    if not has_matches_key:
        inventory_matches = generated.get('inventory_matches', []) if generated.get('success') else []
    try:
        document = save_shopping_note(week, lines, inventory_matches, selected_items=items)
    except RevisionConflict as exc:
        return jsonify({'error': str(exc)}), 409
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400
    filename = out_path.name

    if decisions:
        pantry = pantry_module.load_pantry()
        updated = pantry_module.apply_decisions(decisions, pantry)
        pantry_module.save_pantry(updated)

    return jsonify({"status": "saved", "filename": filename, "items": len(document.rows)})


# ----- Cross-recipe prep tasks -----

@app.route('/api/tasks/<week>', methods=['GET'])
def api_tasks_get(week):
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400
    force = request.args.get("force") in ("1", "true", "yes")
    payload = task_extractor.extract_tasks(week, force=force)
    return jsonify(payload)


@app.route('/api/tasks/<week>/<task_id>/done', methods=['POST'])
@require_token
def api_task_mark_done(week, task_id):
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400
    data = request.get_json(force=True, silent=True) or {}
    done = bool(data.get("done", True))
    result = task_extractor.mark_task_done(week, task_id, done)
    status = 200 if result.get("success") else 404
    return jsonify(result), status


# ----- Briefing (the kitchen block Selene's 06:00 digest carries) -----

@app.route('/api/briefing/kitchen', methods=['GET'])
@require_token
def api_briefing_kitchen():
    """Today's plate, the next kitchen action, urgent expiry, three suggestions.

    Read-only and cheap by contract: it never regenerates the LLM task sidecar,
    because the caller is a 06:00 digest that must not hang. Components that
    cannot be computed are absent and named in ``degraded`` rather than
    silently missing.
    """
    from lib import kitchen_briefing

    raw = request.args.get("date")
    today = None
    if raw:
        try:
            today = date.fromisoformat(raw)
        except ValueError:
            return jsonify({"error": "Invalid date. Expected YYYY-MM-DD"}), 400

    return jsonify(kitchen_briefing.build(today))


# ----- Inventory (receipt-to-pantry; same DB table the pantry API adapts) -----

@app.route('/api/inventory', methods=['GET'])
def api_inventory_list():
    """List inventory items, with optional category/location filters."""
    from lib.inventory import read_inventory
    from lib.expiry import expiry_status

    items = read_inventory()
    category = (request.args.get('category') or '').lower().strip()
    location = (request.args.get('location') or '').lower().strip()
    if category:
        items = [i for i in items if i.category == category]
    if location:
        items = [i for i in items if i.location == location]

    payload = []
    for i in items:
        d = i.to_dict()
        d["expiry_status"] = expiry_status(d.get("expires"))
        payload.append(d)
    return jsonify(payload)


@app.route('/api/use-it-up', methods=['GET'])
def api_use_it_up():
    """Recipes that use up at-risk (expiring) inventory, so nothing is wasted.

    Returns {at_risk: [...], suggestions: [...]} — see lib/use_it_up.suggest.
    Each at_risk item carries its own coverage-ranked `recipes`; `suggestions`
    is the flat, deduplicated view of the same data. Staples are excluded from
    the at-risk list but count as on-hand; only the actionable expiry window is
    surfaced.

    `limit` caps the flat view. `per_item` caps the recipes shown under each
    item — that is the one the grouped UI actually reads.
    """
    from lib import use_it_up

    limit = request.args.get('limit', type=int) or 10
    per_item = request.args.get('per_item', type=int) or use_it_up.RECIPES_PER_ITEM
    return jsonify(use_it_up.generate(limit=limit, per_item=per_item))


@app.route('/api/cook-now', methods=['GET'])
def api_cook_now():
    """Recipes ranked by how much of what they need is already on hand.

    Returns {recipes: [...]} — see lib/cook_now.generate. Each entry carries a
    `group` (the chip it belongs to); the page filters client-side from this one
    payload, so there is no per-chip round trip and no server-side filtering.

    `limit` caps each chip *group*, not the whole list. The page's chips are a
    filter over this payload, so every group with cookable recipes must be in
    it; a global cap taken after the meal-tier weighting left Desserts, Snacks
    and Drinks with nothing behind their chips (see cook_now.generate).
    """
    from lib import cook_now

    limit = request.args.get('limit', type=int)
    if limit is None:
        limit = 30  # absent or unparseable
    elif limit < 0:
        limit = 0  # clamp instead of slicing from the end
    return jsonify(cook_now.generate(limit=limit, per_group=True))


@app.route('/api/cook', methods=['POST'])
@require_token
def api_cook():
    """Mark a recipe cooked: decrement its non-staple ingredients from inventory.

    Body: {recipe: str, servings?: float}. Optional/additive — surfaces true
    partial-package leftovers. Returns the consume summary (see lib/cook).
    """
    from lib.cook import consume_recipe

    data = request.get_json(force=True, silent=True) or {}
    recipe = data.get('recipe')
    if not recipe:
        return jsonify({"error": "'recipe' is required"}), 400
    servings = data.get('servings')
    try:
        servings = float(servings) if servings is not None else 1.0
    except (TypeError, ValueError):
        servings = 1.0
    result = consume_recipe(recipe, servings=servings)
    if result.get("error") == "recipe not found":
        return jsonify(result), 404
    return jsonify(result)


@app.route('/api/inventory/add', methods=['POST'])
def api_inventory_add():
    """Add items to inventory. Body: {items: [{name, quantity, unit, ...}]}."""
    from lib.inventory import (
        InventoryItem, add_items,
        normalize_category, normalize_location, normalize_location_source,
        normalize_source, read_inventory, refresh_inventory_views,
    )
    from lib.expiry import compute_expires
    from lib.storage_locations import place_item

    data = request.get_json(force=True, silent=True)
    if not data or 'items' not in data:
        return jsonify({"error": "Request body must include 'items' array"}), 400

    raw_items = data['items']
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify({"error": "'items' must be a non-empty array"}), 400

    trip_payload = data.get('trip')
    if 'trip' in data:
        if not isinstance(trip_payload, dict):
            return jsonify({
                "error": "'trip' must be an object with a non-empty 'source_id'"
            }), 400
        source_id = trip_payload.get('source_id')
        if not isinstance(source_id, str) or not source_id.strip():
            return jsonify({
                "error": "'trip' must be an object with a non-empty 'source_id'"
            }), 400
        trip_payload = {**trip_payload, 'source_id': source_id.strip()}

    # Default on: tag items with the meal-plan recipe they were bought for.
    # Set {"match_plan": false} to skip (e.g. a pure restock).
    match_plan = data.get('match_plan', True)

    parsed: list[InventoryItem] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        name = (raw.get('name') or '').strip()
        if not name:
            continue
        # Fee lines (sales tax, totes, tips) belong in the price ledger only —
        # they must never become inventory rows.
        if (raw.get('category') or '').lower().strip() == 'fee':
            continue
        try:
            quantity = float(raw.get('quantity', 1) or 1)
        except (ValueError, TypeError):
            quantity = 1.0
        category = normalize_category(raw.get('category'))
        # Explicit location wins; otherwise resolve from the storage table.
        # An explicit one is the caller's stated choice, so it records as manual.
        if raw.get('location'):
            location = normalize_location(raw['location'])
            location_source = 'manual'
        else:
            placement = place_item(name, category)
            location, location_source = placement.location, placement.source
        parsed.append(InventoryItem(
            name=name,
            quantity=quantity,
            unit=(raw.get('unit') or 'ct').strip(),
            category=category,
            location=location,
            location_source=location_source,
            purchased=(raw.get('purchased') or None),
            source=normalize_source(raw.get('source') or 'claude'),
            notes=(raw.get('notes') or '').strip(),
            for_recipe=(raw.get('for_recipe') or None),
            expires=(raw.get('expires') or None),  # else auto-filled in add_items
        ))

    # Fill for_recipe for any item that didn't carry an explicit assignment.
    if match_plan and any(it.for_recipe is None for it in parsed):
        from lib.recipe_matcher import build_plan_index
        index = build_plan_index()
        for it in parsed:
            if it.for_recipe is None:
                matches = index.match(it.name)
                it.for_recipe = ", ".join(matches) if matches else None

    # An all-fee items list is valid when a trip rides along (the ledger still
    # wants the rows) — only 400 when there's nothing to do at all.
    if not parsed and not trip_payload:
        return jsonify({"error": "No valid items provided"}), 400

    # Optional price ledger: a "trip" object turns this add into a recorded
    # shopping trip (photo receipts from the Claude flow). Uses the RAW
    # request dicts so unit_price/line_total survive InventoryItem parsing.
    if trip_payload:
        from lib.inventory_db import record_trip_with_inventory
        from lib.receipt_parser import to_cents

        # for_recipe assignments were computed on InventoryItem (by name);
        # map them back onto the ledger rows so the trip records them too.
        recipe_by_name = {
            it.name.lower().strip(): it.for_recipe for it in parsed
        }
        purchases = [
            {
                "raw_name": it.get('notes') or it.get('name', ''),
                "canonical_name": (it.get('name') or '').lower().strip(),
                "quantity": it.get('quantity', 1),
                "unit": it.get('unit', 'ct'),
                "unit_price_cents": to_cents(it.get('unit_price')),
                "total_cents": to_cents(it.get('line_total')),
                "category": it.get('category', 'other'),
                "for_recipe": (
                    it.get('for_recipe')
                    or recipe_by_name.get((it.get('name') or '').lower().strip())
                ),
            }
            for it in raw_items
            if isinstance(it, dict)
        ]
        for item in parsed:
            if item.expires is None:
                item.expires = compute_expires(
                    item.purchased, item.name, item.category, location=item.location
                )
            item.location_source = normalize_location_source(item.location_source)

        trip_id, result = record_trip_with_inventory(
            {
                "date": trip_payload.get('date', ''),
                "store": trip_payload.get('store', 'HEB'),
                "source": trip_payload.get('source', 'photo'),
                "source_id": trip_payload.get('source_id'),
                "total_cents": to_cents(trip_payload.get('total')),
            },
            purchases,
            [item.to_dict() for item in parsed],
        )
        if trip_id is None:
            result = {
                "added": 0,
                "merged": 0,
                "total": len(read_inventory()),
            }
        else:
            if not parsed:
                result = {"added": 0, "merged": 0, "total": 0}
            refresh_inventory_views()
    else:
        result = add_items(parsed)

    staple_links.link_pending_async()
    return jsonify({"status": "ok", **result})


@app.route('/api/inventory/paste', methods=['POST'])
def api_inventory_paste():
    """Bulk-add from a pasted markdown table (preview-then-commit).

    Body: {markdown: str, commit?: bool}. With commit=false (default) returns
    the parsed + routed rows for confirmation without writing; with commit=true
    persists them via inventory.add_items.
    """
    from lib import receipt_paster

    data = request.get_json(force=True, silent=True) or {}
    markdown = data.get('markdown')
    if not markdown or not markdown.strip():
        return jsonify({"error": "'markdown' is required"}), 400

    if data.get('commit'):
        result = receipt_paster.commit(markdown)
        staple_links.link_pending_async()
        return jsonify({"status": "committed", **result})
    return jsonify({"status": "preview", **receipt_paster.preview(markdown)})


@app.route('/api/receipt/paste', methods=['POST'])
def api_receipt_paste():
    """Ingest a photographed HEB receipt as pasted schema JSON (preview/commit).

    Body: {json: str, commit?: bool}. The JSON is what the Claude iOS app emits
    from a receipt photo (matching RECEIPT_SCHEMA). commit=false (default)
    dry-runs and returns routed items + reconciliation for confirmation;
    commit=true records the trip + priced purchases + non-fee inventory via the
    shared ``receipt_ingest`` engine. Returns 400 on unparseable JSON.

    The response carries two orthogonal fields: ``mode`` (preview|committed) and
    ``status`` (ingested|needs_review|skipped) from the ingest engine.
    """
    from lib import receipt_ingest

    data = request.get_json(force=True, silent=True) or {}
    text = data.get('json') or data.get('text')
    if not text or not str(text).strip():
        return jsonify({"error": "'json' is required"}), 400

    if data.get('commit'):
        result = receipt_ingest.commit(text)
        if "error" in result:
            return jsonify(result), 400
        staple_links.link_pending_async()
        return jsonify({"mode": "committed", **result})

    result = receipt_ingest.preview(text)
    if "error" in result:
        return jsonify(result), 400
    return jsonify({"mode": "preview", **result})


@app.route('/api/receipt/prompt', methods=['GET'])
def api_receipt_prompt():
    """The prompt to paste (with a receipt photo) into the Claude iOS app."""
    from prompts.receipt_extraction import build_receipt_photo_prompt

    return build_receipt_photo_prompt(), 200, {'Content-Type': 'text/plain; charset=utf-8'}


@app.route('/api/inventory/remove', methods=['POST'])
def api_inventory_remove():
    """Remove an item. Body: {name, location?}."""
    from lib.inventory import remove_item

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name'):
        return jsonify({"error": "'name' is required"}), 400

    removed = remove_item(data['name'], data.get('location'))
    if not removed:
        return jsonify({"status": "not_found"}), 404
    return jsonify({"status": "removed"})


@app.route('/api/inventory/update', methods=['POST'])
def api_inventory_update():
    """Update an item's quantity. Body: {name, quantity, location?}."""
    from lib.inventory import update_quantity

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name') or 'quantity' not in data:
        return jsonify({"error": "'name' and 'quantity' are required"}), 400
    try:
        quantity = float(data['quantity'])
    except (ValueError, TypeError):
        return jsonify({"error": "'quantity' must be a number"}), 400

    updated = update_quantity(data['name'], quantity, data.get('location'))
    if not updated:
        return jsonify({"status": "not_found"}), 404
    return jsonify({"status": "updated"})


@app.route('/api/inventory/extend', methods=['POST'])
def api_inventory_extend():
    """Add time to an item's expiry. Body: {name, days, location?}.

    Sets expires = today + days (works on no-expiry items too). Ungated,
    like the sibling add/remove/update routes.
    """
    from lib.inventory import extend_expiry
    from lib.expiry import expiry_status

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name') or 'days' not in data:
        return jsonify({"error": "'name' and 'days' are required"}), 400
    try:
        days = int(data['days'])
    except (ValueError, TypeError):
        return jsonify({"error": "'days' must be an integer"}), 400

    item = extend_expiry(data['name'], days, data.get('location'))
    if item is None:
        return jsonify({"status": "not_found"}), 404
    d = item.to_dict()
    d["expiry_status"] = expiry_status(d.get("expires"))
    return jsonify({"status": "extended", "item": d})


def _serialize_item(item):
    """An InventoryItem as a dict plus its computed expiry_status."""
    from lib.expiry import expiry_status

    d = item.to_dict()
    d["expiry_status"] = expiry_status(d.get("expires"))
    return d


def _item_response(item, status):
    """Serialize an InventoryItem with computed expiry_status, or 404 if None."""
    if item is None:
        return jsonify({"status": "not_found"}), 404
    return jsonify({"status": status, "item": _serialize_item(item)})


@app.route('/api/inventory/set-expiry', methods=['POST'])
def api_inventory_set_expiry():
    """Set an item's expiry to an absolute date, or clear it.

    Body: {name, expires: "YYYY-MM-DD" | null, location?}. Ungated, like the
    sibling add/remove/update/extend routes.
    """
    from lib.inventory import set_expiry

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name') or 'expires' not in data:
        return jsonify({"error": "'name' and 'expires' are required"}), 400
    expires = data['expires']
    if expires is not None and not isinstance(expires, str):
        return jsonify({"error": "'expires' must be an ISO date string or null"}), 400

    item = set_expiry(data['name'], expires, data.get('location'))
    return _item_response(item, "expiry_set")


@app.route('/api/inventory/set-category', methods=['POST'])
def api_inventory_set_category():
    """Change an item's category. Body: {name, category, location?}. Ungated."""
    from lib.inventory import set_category

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name') or not data.get('category'):
        return jsonify({"error": "'name' and 'category' are required"}), 400

    item = set_category(data['name'], data['category'], data.get('location'))
    return _item_response(item, "category_set")


@app.route('/api/inventory/move', methods=['POST'])
def api_inventory_move():
    """Move an item to a new location, merging on collision.

    Body: {name, to_location, location?} where `location` is the current-row
    match filter and `to_location` is the destination. Ungated.
    """
    from lib.inventory import move_item

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name') or not data.get('to_location'):
        return jsonify({"error": "'name' and 'to_location' are required"}), 400

    item = move_item(data['name'], data['to_location'], data.get('location'))
    return _item_response(item, "moved")


@app.route('/api/inventory/freeze', methods=['POST'])
def api_inventory_freeze():
    """Mark an item as frozen: move to freezer, category=frozen, clear expiry.

    Body: {name, location?}. Ungated.
    """
    from lib.inventory import freeze_item

    data = request.get_json(force=True, silent=True)
    if not data or not data.get('name'):
        return jsonify({"error": "'name' is required"}), 400

    item = freeze_item(data['name'], data.get('location'))
    return _item_response(item, "frozen")


@app.route('/api/inventory/bulk', methods=['POST'])
def api_inventory_bulk():
    """Apply one action to many items in a single write.

    Body: {action, refs, days?, expires?, category?, to_location?} where
    `action` is one of remove | extend | set-expiry | set-category | move |
    freeze, and each ref is {name, unit, location} — the real uniqueness key,
    all three fields required. Ungated, like the sibling /api/inventory/* routes.

    Refs matching nothing come back in `not_found` instead of 404-ing the call:
    the client's list can be stale, and one dead ref must not discard the rest
    of the edits.
    """
    from lib.inventory import bulk_apply

    data = request.get_json(force=True, silent=True) or {}
    if not data.get('action'):
        return jsonify({"error": "'action' is required"}), 400
    refs = data.get('refs')
    if not isinstance(refs, list) or not refs:
        return jsonify({"error": "'refs' must be a non-empty list"}), 400

    params = {k: data[k] for k in ('days', 'expires', 'category', 'to_location')
              if k in data}
    try:
        result = bulk_apply(data['action'], refs, **params)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    return jsonify({
        "status": "applied",
        "applied": result["applied"],
        "items": [_serialize_item(i) for i in result["items"]],
        "removed": [_serialize_item(i) for i in result["removed"]],
        "not_found": result["not_found"],
    })


@app.route('/api/receipts/trips', methods=['GET'])
@require_token
def api_receipt_trips():
    """Recent shopping trips (newest first)."""
    from lib.inventory_db import fetch_trips
    return jsonify(fetch_trips())


@app.route('/api/receipts/trips/<int:trip_id>', methods=['GET'])
@require_token
def api_receipt_trip(trip_id):
    """One trip plus its purchase lines."""
    from lib.inventory_db import fetch_trip
    result = fetch_trip(trip_id)
    if result is None:
        return jsonify({"error": f"Trip not found: {trip_id}"}), 404
    return jsonify(result)


@app.route('/api/price/trends', methods=['GET'])
@require_token
def api_price_trends():
    """Structured price-tracker data (spending, by-category, trends)."""
    from lib.price_dashboard import compute_price_data
    return jsonify(compute_price_data())


@app.route('/api/nutrition/<week>', methods=['GET'])
@require_token
def api_nutrition(week):
    """Structured nutrition dashboard for a week (JSON projection of the
    same data that backs Nutrition Dashboard.md)."""
    if not re.match(r'^\d{4}-W\d{2}$', week):
        return jsonify({"error": "Invalid week format. Expected YYYY-WNN"}), 400

    from lib.nutrition_dashboard import compute_dashboard
    try:
        return jsonify(compute_dashboard(week, paths.vault_root()))
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _nutrition_review_norm(item: str) -> str:
    """Normalize an ingredient item exactly like ``nutrition_engine._resolve_food``
    so resolutions/cache entries pinned here line up with what the engine looks
    up during recompute."""
    from lib.nutrition_engine import normalize_ingredient_key
    return normalize_ingredient_key(item)


def _result_summary(result) -> dict:
    """Shared JSON-able summary of a ``RecipeNutritionResult`` for the
    nutrition-review ``/resolve`` and ``/recompute`` responses."""
    return {
        "per_serving": result.per_serving.to_dict(),
        "coverage": result.coverage,
        "confidence": result.confidence,
        "unmatched": result.unmatched,
        "needs_review": result.needs_review,
        "sanity_flags": result.sanity_flags,
    }


@app.route('/api/nutrition-review/recipes', methods=['GET'])
@require_token
def api_nutrition_review_list():
    """Ranked queue of recipes needing nutrition review, worst (lowest
    coverage, then lowest confidence) first. Reads frontmatter only — fast,
    no live recomputation."""
    recipes_dir = paths.recipes_dir()
    rows = []
    for filepath in sorted(recipes_dir.glob("*.md")):
        if filepath.name.startswith("."):
            continue
        try:
            content = filepath.read_text(encoding="utf-8")
            fm = parse_recipe_file(content)["frontmatter"]
        except Exception:
            continue
        if fm.get("nutrition_calories") is None:
            continue

        coverage = fm.get("nutrition_coverage")
        coverage = float(coverage) if isinstance(coverage, (int, float)) else 0.0
        confidence = fm.get("nutrition_confidence")
        confidence = float(confidence) if isinstance(confidence, (int, float)) else 0.0
        unmatched_raw = fm.get("nutrition_unmatched") or ""
        unmatched = [u.strip() for u in str(unmatched_raw).split(";") if u.strip()]

        # Scoped nutrition verdict is the source of truth; fall back to the
        # shared (escalate-only) flag for recipes backfilled before that key
        # existed.
        scoped_review = fm.get("nutrition_needs_review")
        needs_review = scoped_review if scoped_review is not None else fm.get("needs_review", False)

        implausible_flags = nutrition_quality.implausible(fm)[1]
        rows.append({
            "name": filepath.stem,
            "coverage": coverage,
            "confidence": confidence,
            "calories": fm.get("nutrition_calories"),
            "protein": fm.get("nutrition_protein"),
            "needs_review": bool(needs_review),
            "unmatched": unmatched,
            "flags": implausible_flags,
            "implausibility": nutrition_quality.implausibility_score(fm),
        })

    # Worst-first by how badly the per-serving numbers violate plausible
    # bounds, then by coverage. Sorting on coverage alone put the catastrophes
    # at the *bottom* of the queue built to catch them: every resolution error
    # leaves coverage at 1.0, so a recipe claiming 244 g protein per serving
    # sorted below one that merely failed to match a garnish.
    rows.sort(key=lambda r: (-r["implausibility"], r["coverage"], r["confidence"]))
    return jsonify(rows)


@app.route('/api/nutrition-review/recipe/<name>', methods=['GET'])
@require_token
def api_nutrition_review_detail(name):
    """Recompute one recipe's nutrition live (deterministic — no LLM) and
    return an audit-trail view with USDA candidates for any weak/unresolved
    line, for the human review UI."""
    import backfill_nutrition
    from lib import food_db, inventory_db

    recipes_dir = paths.recipes_dir()
    filepath = (recipes_dir / f"{name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()) or not filepath.exists():
        return jsonify({"error": f"Recipe not found: {name}"}), 404

    query = request.args.get("q")
    if query:
        # Free-text re-query: the human typed a better search term for a
        # weak line's "Search…" box. Not tied to any particular ingredient
        # line, so return candidates at the top level instead of per-line.
        try:
            candidates = [
                {"source_id": c.source_id, "description": c.description}
                for c in (food_db.usda_search(query) or [])[:10]
            ]
        except Exception:
            candidates = []
        return jsonify({"name": name, "query": query, "candidates": candidates})

    content = filepath.read_text(encoding="utf-8")
    parsed = parse_recipe_file(content)
    ingredients = backfill_nutrition.extract_ingredients(parsed["body"])
    result = calculate_recipe_nutrition(
        ingredients, parsed["frontmatter"].get("servings"),
        resolution_provider="none", portion_provider="none",
    )
    if result is None:
        return jsonify({"error": "No ingredients could be resolved"}), 404

    lines = []
    for li in result.line_items:
        weak = li.needs_review or li.confidence < 0.8
        norm = _nutrition_review_norm(li.item)
        candidates = []
        if weak:
            try:
                candidates = [
                    {"source_id": c.source_id, "description": c.description}
                    for c in (food_db.usda_search(norm) or [])[:5]
                ]
            except Exception:
                candidates = []
        description = ""
        if li.food_source:
            cached = inventory_db.get_food_cache(norm, li.food_source)
            if cached:
                description = cached.get("description", "")
        lines.append({
            "item": li.item,
            "amount": li.amount,
            "unit": li.unit,
            "grams": li.grams,
            "grams_method": li.grams_method,
            "food_source": li.food_source,
            "food_description": description,
            "confidence": li.confidence,
            "needs_review": li.needs_review,
            "candidates": candidates,
        })

    return jsonify({
        "name": name,
        "servings": result.servings_used,
        "result": {
            "per_serving": result.per_serving.to_dict(),
            "coverage": result.coverage,
            "confidence": result.confidence,
            "unmatched": result.unmatched,
            "sanity_flags": result.sanity_flags,
        },
        "lines": lines,
    })


def _recompute_and_write(recipe_name: str):
    """Recompute one recipe file's nutrition and persist it.

    Returns ``(result, error)`` — exactly one is set. ``error`` distinguishes
    the two cheap-to-tell-apart failure modes: the recipe file doesn't exist,
    or it exists but no ingredient line could be resolved at all.
    """
    import backfill_nutrition

    recipes_dir = paths.recipes_dir()
    filepath = (recipes_dir / f"{recipe_name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()) or not filepath.exists():
        return None, f"recipe not found: {recipe_name}"

    content = filepath.read_text(encoding="utf-8")
    parsed = parse_recipe_file(content)
    ingredients = backfill_nutrition.extract_ingredients(parsed["body"])
    result = calculate_recipe_nutrition(ingredients, parsed["frontmatter"].get("servings"))
    if result is None:
        return None, "no ingredients could be resolved"

    create_backup(filepath)
    backfill_nutrition.write_nutrition_to_file(filepath, result)
    return result, None


@app.route('/api/recipes/<name>/servings', methods=['POST'])
@require_token
def api_set_servings(name):
    """Set a recipe's servings count and recompute its nutrition per serving.

    This is the fix for the worst ambiguity on a recipe page. The engine derives
    per-serving macros as ``total / servings``; when ``servings`` is missing it
    falls back to 1 and publishes the **whole-batch** total, which the page then
    displays under the same heading as every genuinely per-serving recipe. A
    tray of yogurt pops reads as a 1,339-calorie serving.

    A count typed by a human is a measurement, not an inference, so any
    ``servings_inferred`` / ``servings_needs_review`` flag left by
    ``scripts/backfill_servings.py`` is cleared — the same rule that script uses
    for a yield the recipe states outright.
    """
    from lib import frontmatter

    data = request.get_json(force=True, silent=True) or {}
    raw = data.get("servings")
    try:
        servings = int(raw)
    except (TypeError, ValueError):
        return jsonify({"error": "'servings' must be a whole number"}), 400
    if servings < 1 or servings > 200:
        return jsonify({"error": "'servings' must be between 1 and 200"}), 400

    recipes_dir = paths.recipes_dir()
    filepath = (recipes_dir / f"{name}.md").resolve()
    if not filepath.is_relative_to(recipes_dir.resolve()) or not filepath.exists():
        return jsonify({"error": f"Recipe not found: {name}"}), 404

    create_backup(filepath)
    content = filepath.read_text(encoding="utf-8")
    new = frontmatter.apply(
        content, {"servings": servings},
        ("servings", "servings_inferred", "servings_needs_review"),
        ("servings_inferred", "servings_needs_review"),
    )
    if new is None:
        return jsonify({"error": "Could not update the recipe's frontmatter"}), 500
    filepath.write_text(new, encoding="utf-8")

    # Stored macros were computed against the old servings count, so they are
    # wrong the instant this changes. Recompute rather than leave the page
    # showing batch totals under a now-correct "per serving" label.
    result, error = _recompute_and_write(name)
    if result is None:
        return jsonify({"servings": servings, "nutrition": None,
                        "warning": error or "nutrition could not be recomputed"})
    return jsonify({"servings": servings, **_result_summary(result)})


@app.route('/api/nutrition-review/resolve', methods=['POST'])
@require_token
def api_nutrition_review_resolve():
    """Pin a human food match (or mark an item resolved-as-zero) so the
    nutrition engine's cache picks it up on the next recompute. When
    ``recipe`` is given, also recompute + persist that recipe's nutrition."""
    from lib import food_db, inventory_db

    data = request.get_json(force=True, silent=True) or {}
    item = data.get("item")
    if not item:
        return jsonify({"error": "'item' is required"}), 400
    norm = _nutrition_review_norm(item)
    if not norm:
        return jsonify({"error": f"'{item}' normalizes to empty"}), 400

    if data.get("negligible"):
        inventory_db.put_food_resolution(norm, "none", "0", 1.0, "human-negligible")
    else:
        source_id = data.get("source_id")
        if not source_id:
            return jsonify({"error": "'source_id' is required unless negligible"}), 400
        detail = food_db.usda_food_detail(source_id)
        if detail is None:
            return jsonify({"error": f"USDA detail not found for {source_id}"}), 404
        # A human just confirmed this is the right food. Real USDA detail
        # lookups usually carry a usable density/portions; when the source
        # doesn't (e.g. an item outside our curated staples), default to a
        # water-like density rather than leaving a confirmed match stuck
        # "unresolved" for grams forever.
        density = detail.density_g_per_ml if detail.density_g_per_ml is not None else 1.0
        record = {
            "query_norm": norm,
            "source": "usda",
            "source_id": detail.source_id,
            "description": detail.description,
            "per_100g": detail.per_100g.to_dict(),
            "portions": detail.portions,
            "density_g_per_ml": density,
        }
        inventory_db.put_food_cache(record)
        inventory_db.put_food_resolution(norm, "usda", source_id, 1.0, "human")

    response = {"status": "ok"}
    recipe = data.get("recipe")
    if recipe:
        result, error = _recompute_and_write(recipe)
        if result is not None:
            response["recipe_result"] = _result_summary(result)
        else:
            # The pin above still succeeded — surface the recompute failure
            # separately so the UI can tell "pinned but couldn't recompute"
            # from "everything worked".
            response["recipe_error"] = error
    return jsonify(response)


@app.route('/api/nutrition-review/recompute', methods=['POST'])
@require_token
def api_nutrition_review_recompute():
    """Rerun the nutrition engine for one recipe file and persist + return
    the new summary."""
    data = request.get_json(force=True, silent=True) or {}
    recipe = data.get("recipe")
    if not recipe:
        return jsonify({"error": "'recipe' is required"}), 400

    result, error = _recompute_and_write(recipe)
    if result is None:
        return jsonify({"error": error or f"Recipe not found or unresolvable: {recipe}"}), 404

    return jsonify({"name": recipe, **_result_summary(result)})


@app.route('/api/system-health', methods=['GET'])
def api_system_health():
    """System health JSON: Ollama, vault, recent recipes, run/failure logs, Reminders queue."""
    from lib import health
    return jsonify(health.get_system_health())


@app.route('/system-health', methods=['GET'])
def system_health_dashboard():
    """Interactive system health dashboard."""
    return _serve_page('system_health.html')


@app.route('/nutrition-review', methods=['GET'])
def nutrition_review_page():
    """Human review UI for weak/unresolved nutrition matches."""
    return _serve_page('nutrition_review.html')


@app.route('/review')
def review_page():
    """Mobile inventory scan/review page: remove or extend expiry per item."""
    return _serve_page('review.html')


@app.route('/cook-now')
def cook_now_page():
    """What you could cook right now, filterable by meal type."""
    return _serve_page('cook_now.html')


@app.route('/add-recipe', methods=['GET'])
def add_recipe_page():
    """Paste a recipe/video link; the page POSTs it to /extract and reports back."""
    return _serve_page('add_recipe.html')


@app.route('/nutrition', methods=['GET'])
def nutrition_page():
    """Weekly nutrition lives on Plan your week; this path is the Home page's link to it.

    Goes to the *current* week (Plan your week alone defaults to next week).
    A valid ?week= is passed through; anything else falls back to this week.
    """
    from flask import redirect
    from lib.plan_week import current_week
    from lib.window_view import parse_start
    raw_start = request.args.get('start')
    if raw_start is not None and not request.args.get('week'):
        try:
            start = ('today' if raw_start.strip() == 'today'
                     else parse_start(raw_start).isoformat())
            return redirect(f'/plan-week?start={start}', code=302)
        except ValueError:
            pass
    week = request.args.get('week', '')
    if not re.match(r'^\d{4}-W\d{2}$', week):
        week = current_week()
    return redirect(f'/plan-week?week={week}', code=302)


@app.route('/receipt-paste', methods=['GET'])
def receipt_paste_page():
    """Paste a photographed-receipt JSON (from the Claude app), preview, ingest."""
    return _serve_page('receipt_paste.html')


@app.route('/meal-calendar', methods=['GET'])
def meal_calendar_page():
    """Read-only agenda of a week's plan: day by day, meal by meal.

    The planner is an editor; this is the glanceable list. It renders client-side
    from /api/week-board/<week> (``planned_meals``), so it can never disagree
    with the planner about what is on a day.
    """
    from lib import window_view
    from lib.today import today

    raw_start = request.args.get('start')
    if raw_start is None:
        blob = 'null'
    else:
        start, bad = _window_start_or_error(raw_start)
        if bad:
            return bad
        # The server owns the window and today's date; the page never asks the
        # browser clock. '<' is escaped so the blob cannot close the script tag.
        blob = json.dumps({'start': start.isoformat(),
                           'today': today().isoformat()}).replace('<', '\\u003c')
    return _serve_page('meal_calendar.html', [('__WINDOW_VIEW__', blob)]), 200, \
        {'Content-Type': 'text/html'}


@app.route('/recent', methods=['GET'])
def recent_page():
    """Recipes newest-first by when they arrived — the extraction pipeline's out-tray.

    Ordered by file birth time, not mtime: the nutrition resolver rewrites recipe
    files long after they land, so an mtime ordering would reshuffle this list on
    every backfill and stop meaning "recently added" at all.
    """
    from lib import kitchen_today

    from lib.recipe_index import get_recipe_index
    try:
        index = get_recipe_index(paths.recipes_dir())
    except Exception:
        index = []
    recipes = kitchen_today.recent_recipes(recipe_index=index)
    held = {r.get("source_url") for r in index if r.get("source_url")}
    newest = recipes[0]["added"] if recipes else None
    sub = (f"{len(recipes)} most recent · newest "
           f"{kitchen_today.arrival_word(newest, date.today()).lower()}"
           if newest else "nothing extracted yet")
    html = _serve_page('recent.html', [
        ('<!--SUB-->', sub),
        ('<!--FAILED-->', kitchen_today.render_import_failures_html(
            kitchen_today.import_failures(known_urls=held))),
        ('<!--RECENT-->', kitchen_today.render_recent_html(recipes)),
    ])
    return html, 200, {'Content-Type': 'text/html'}


@app.route('/prep', methods=['GET'])
def prep_page():
    """Today's kitchen prep — the panel that used to float on the meal planner.

    Prep is a *today* object; the planner is a *week* screen. It lives here so
    it's reachable from the home page you actually open, and can be pushed to
    Reminders. Unlike the home-page card, this route may regenerate a stale task
    sidecar (an LLM pass) — that cost belongs on the page you opened on purpose.
    """
    from lib import kitchen_today

    raw_start = request.args.get('start')
    if raw_start is not None:
        return _prep_window_page(raw_start)

    prep = kitchen_today.prep_tasks()
    todays, ahead = prep["today"], prep["ahead"]
    undone = [t for t in todays if not t.get("done")]
    if todays:
        sub = (f"{len(undone)} of {len(todays)} left for {prep['day'].lower()}"
               if undone else f"all done for {prep['day'].lower()} 🎉")
    elif ahead:
        sub = f"nothing due today · {len(ahead)} you could pull forward"
    else:
        sub = "nothing planned for this week yet"

    html = _serve_page('prep.html', [
        ('<!--SUB-->', sub),
        ('<!--WEEK-->', prep["week"]),
        # Asked here because this is a page you already open in the kitchen. The
        # verdict-nudge agent has been sending Reminders that say "Open the
        # planner, tap ⋮ → Make again" — directions to a chore rather than a way
        # out of it, which is why 14 of 16 cooks carry no verdict.
        ('<!--VERDICT-->',
         kitchen_today.render_verdict_html(kitchen_today.verdict_prompt())),
        ('<!--PREP-->',
         '<div class="weeknav"><span></span>'
         '<a href="/prep?start=today">Next 7 days →</a></div>'
         + kitchen_today.render_prep_html(prep)),
    ])
    return html, 200, {'Content-Type': 'text/html'}


def _prep_window_page(raw_start: str):
    """``/prep?start=``: prep for the seven days from ``raw_start``.

    Read-only apart from the ticks the page itself POSTs, each to the week that
    owns the task. No LLM runs while rendering (see prep_tasks_for_window).
    """
    from lib import kitchen_today, plan_week, window_view
    from lib.today import today

    start, bad = _window_start_or_error(raw_start)
    if bad:
        return bad
    prep = kitchen_today.prep_tasks_for_window(start)
    nav = plan_week.window_nav_html(start, '', prep["label"], path='/prep', whole_week_href='/prep')
    html = _serve_page('prep.html', [
        ('<!--SUB-->', str(escape(prep["label"]))),
        ('<!--WEEK-->', ''),
        ('<!--VERDICT-->',
         kitchen_today.render_verdict_html(kitchen_today.verdict_prompt(today()))),
        ('<!--PREP-->', nav + kitchen_today.render_prep_html(prep, window=True)),
    ])
    return html, 200, {'Content-Type': 'text/html'}


@app.route('/api/prep/reminders', methods=['POST'])
@require_token
def api_prep_to_reminders():
    """Push prep steps into a Reminders list called 'Prep'.

    A separate list from 'Shopping' on purpose: a grocery run and an afternoon
    of cooking interleaved in one list is neither.

    `scope` is "today" (the default) or "ahead". Today's steps and get-ahead
    steps are never sent together — mixing "do this now" with "you could do this
    for Friday" in one flat list is how a task list stops being trusted.
    """
    from lib import kitchen_today
    from lib.reminders import add_to_reminders

    data = request.get_json(force=True, silent=True) or {}
    scope = "ahead" if data.get("scope") == "ahead" else "today"

    from lib.apple_integration import service as apple_service
    from datetime import date
    week = data.get('week') or date.today().strftime('%G-W%V')
    try:
        queued = apple_service.enqueue('prep', week)
    except (apple_service.InvalidPayload, apple_service.RevisionConflict, apple_service.SourceUnavailable) as exc:
        return jsonify(error=str(exc), queued=0, delivered=0), 409
    if queued is not None:
        return jsonify({**queued, 'list': 'Prep', 'scope': scope})

    prep = kitchen_today.prep_tasks()
    items = [
        f"{t['text']} — {t['recipe']}" if t.get("recipe") else t.get("text", "")
        for t in prep[scope] if not t.get("done") and t.get("text")
    ]
    if not items:
        return jsonify({"sent": 0, "list": "Prep", "scope": scope, "queued": 0, "delivered": 0})
    try:
        sent = add_to_reminders(items, "Prep")
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify({"sent": sent, "list": "Prep", "scope": scope, "queued": 0, "delivered": sent})


@app.route('/', methods=['GET'])
def home_page():
    """The web home page: meals, groceries and inventory on one screen.

    The shell renders with no data in it — each column fetches its own — so this
    route never waits on anything slower than the verdict lookup. The full page
    registry stays reachable from the header's popover, so nothing is orphaned.
    """
    from lib import kitchen_today, web_dashboard

    today = date.today()
    return _serve_page('home.html', [
        ('<!--TODAY_HEADING-->', today.strftime('%A, %b %-d')),
        ('<!--VERDICT-->',
         kitchen_today.render_verdict_html(kitchen_today.verdict_prompt(today))),
        ('<!--SECTIONS-->', web_dashboard.render_html()),
    ])


if __name__ == '__main__':
    try:
        import setproctitle
        setproctitle.setproctitle('kitchenos-api')
    except ImportError:
        pass
    port = int(os.getenv('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)
