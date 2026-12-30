"""Remote MCP server: tool exposure, annotations, and the HTTP surface."""
import asyncio
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import mcp_server
from lib.mcp_oauth import set_passphrase
from remote_mcp_server import build_app

PUBLIC = "https://kitchen.example.ts.net:10000"

READ_ONLY = {"search_recipes", "find_recipes_by_ingredients", "get_recipe", "get_meal_plan",
             "get_shopping_list", "preview_shopping_list", "list_inventory", "use_it_up", "cook_now",
             "get_nutrition_targets", "get_schedule", "get_food_log",
             "get_default_reminders_list", "list_staples"}
WRITES = {"save_recipe", "set_pairings", "extract_recipe", "generate_shopping_list", "check_off_shopping_item",
          "send_to_reminders", "set_default_reminders_list", "add_to_inventory", "update_inventory_item", "remove_from_inventory",
          "cook_recipe", "log_food", "update_food_log_entry", "delete_food_log_entry", "log_water",
          "add_food_log_note",
          "add_meal_to_plan", "remove_meal_from_plan", "set_cook_for_others",
          "add_shopping_item", "add_staple", "remove_staple", "set_staple_match"}


def _tools(server):
    return {t.name: t for t in asyncio.run(server.list_tools())}


class TestToolExposure:
    def test_remote_set_is_exact(self):
        assert set(_tools(mcp_server.build_server(remote=True))) == READ_ONLY | WRITES

    def test_local_keeps_everything(self):
        assert set(_tools(mcp_server.mcp)) == READ_ONLY | WRITES | {"update_meal_plan", "create_things_task"}

    def test_every_exclusion_has_a_reason(self):
        excluded = {fn.__name__ for fn, _, remote in mcp_server.TOOLS if not remote}
        assert excluded == set(mcp_server.REMOTE_EXCLUDED_REASONS)

    @pytest.mark.parametrize("name", sorted(READ_ONLY))
    def test_read_only_annotated(self, name):
        assert _tools(mcp_server.mcp)[name].annotations.readOnlyHint is True

    @pytest.mark.parametrize("name", sorted(WRITES))
    def test_writes_annotated(self, name):
        assert _tools(mcp_server.mcp)[name].annotations.readOnlyHint is False


class TestNewTools:
    def test_week_defaults_to_current(self):
        assert mcp_server._week(None).count("-W") == 1
        assert mcp_server._week(" 2026-W07 ") == "2026-W07"

    @patch("mcp_server._require_api", return_value=None)
    @patch("mcp_server._get_saved_shopping_list")
    def test_get_shopping_list_lists_unchecked_first(self, saved, _):
        saved.return_value = {"rows": [{"text": "eggs", "completed": True},
                                       {"text": "rice", "completed": False}], "content_hash": "h"}
        out = mcp_server.get_shopping_list("2026-W49")
        assert out.index("[ ] #2 rice") < out.index("[x] #1 eggs") and "1 to buy, 1 checked off" in out

    @patch("mcp_server._require_api", return_value=None)
    @patch("mcp_server._search_recipes")
    def test_search_caps_and_passes_ingredient(self, search, _):
        search.return_value = [{"name": f"R{i}"} for i in range(5)]
        out = mcp_server.search_recipes(ingredient="tofu", limit=2)
        search.assert_called_once_with(query=None, cuisine=None, protein=None, ingredient="tofu")
        assert "Found 5" in out and "3 more" in out


class TestCheckOff:
    DOC = {"week": "2026-W49", "content_hash": "a" * 64, "rows": [
        {"id": "gen:aaa", "text": "4 garlic cloves", "completed": False},
        {"id": "gen:bbb", "text": "1 garlic bulb", "completed": False},
        {"id": "gen:ccc", "text": "2 limes", "completed": False}]}

    @patch("lib.mcp_tools.requests.post")
    @patch("lib.mcp_tools.get_saved_shopping_list")
    def test_unique_substring_posts_hash_and_row(self, saved, post):
        from lib.mcp_tools import set_shopping_item_checked
        saved.return_value = self.DOC
        post.return_value.json.return_value = {"rows": []}
        result = set_shopping_item_checked("2026-W49", "lime")
        body = post.call_args.kwargs["json"]
        assert result == {"status": "updated", "item": "2 limes", "checked": True}
        assert body["row_id"] == "gen:ccc" and body["expected_hash"] == "a" * 64 and body["completed"] is True

    @patch("lib.mcp_tools.requests.post")
    @patch("lib.mcp_tools.get_saved_shopping_list")
    def test_ambiguous_refuses(self, saved, post):
        from lib.mcp_tools import set_shopping_item_checked
        saved.return_value = self.DOC
        result = set_shopping_item_checked("2026-W49", "garlic")
        assert "2 rows" in result["error"] and post.call_count == 0

    @patch("lib.mcp_tools.requests.post")
    @patch("lib.mcp_tools.get_saved_shopping_list")
    def test_exact_text_beats_substring(self, saved, post):
        from lib.mcp_tools import set_shopping_item_checked
        saved.return_value = self.DOC
        post.return_value.json.return_value = {"rows": []}
        assert set_shopping_item_checked("2026-W49", "4 GARLIC CLOVES")["item"] == "4 garlic cloves"

    @patch("lib.mcp_tools.requests.post")
    @patch("lib.mcp_tools.get_saved_shopping_list")
    def test_conflict_surfaces(self, saved, post):
        from lib.mcp_tools import set_shopping_item_checked
        saved.return_value = self.DOC
        post.return_value.json.return_value = {"error": "changed elsewhere"}
        assert set_shopping_item_checked("2026-W49", "lime") == {"error": "changed elsewhere"}


class TestDuplicateTextRows:
    """The W51 report: two rows read "frozen potstickers", one tagged fallback."""

    DOC = {"week": "2026-W51", "content_hash": "b" * 64, "rows": [
        {"id": "gen:aaa", "text": "2 limes", "completed": True, "tag": None},
        {"id": "manual:111", "text": "frozen potstickers", "completed": False, "tag": "fallback"},
        {"id": "manual:222", "text": "frozen potstickers", "completed": False, "tag": None}]}

    def _check(self, item, checked=True, doc=None, **kw):
        from lib.mcp_tools import set_shopping_item_checked
        with patch("lib.mcp_tools.requests.post") as post, \
                patch("lib.mcp_tools.get_saved_shopping_list", return_value=doc or self.DOC):
            post.return_value.json.return_value = {"rows": []}
            result = set_shopping_item_checked("2026-W51", item, checked, **kw)
            return result, post

    def test_bare_text_is_ambiguous_with_distinguishable_candidates(self):
        result, post = self._check("frozen potstickers")
        assert "2 rows" in result["error"] and post.call_count == 0
        handles = [c["handle"] for c in result["candidates"]]
        assert handles == ["#2", "#3"]
        assert [c["tag"] for c in result["candidates"]] == ["fallback", None]
        assert all(c["completed"] is False for c in result["candidates"])

    def test_hash_position_checks_exactly_that_row(self):
        for handle, row_id in (("#2 frozen potstickers (fallback)", "manual:111"),
                               ("#3 frozen potstickers", "manual:222"),
                               (" #3 Frozen Potstickers ", "manual:222")):
            result, post = self._check(handle)
            assert result["status"] == "updated", result
            body = post.call_args.kwargs["json"]
            assert body["row_id"] == row_id and body["expected_hash"] == "b" * 64

    def test_position_is_in_api_order_not_display_order(self):
        # "2 limes" is checked, so it prints last, but it is still #1.
        result, post = self._check("#1 2 limes")
        assert post.call_args.kwargs["json"]["row_id"] == "gen:aaa"

    def test_out_of_range_position_is_a_clear_error(self):
        for bad in ("#0", "#4", "#99", "#4 frozen potstickers"):
            result, post = self._check(bad, list_version="bbbbbbbb")
            assert "no row #" in result["error"].lower() and "3 rows" in result["error"]
            assert post.call_count == 0

    def test_full_row_id_still_works(self):
        result, post = self._check("manual:222")
        assert post.call_args.kwargs["json"]["row_id"] == "manual:222"

    def test_fallback_tag_selects_the_fallback_row(self):
        for q in ("frozen potstickers (fallback)", "Frozen Potstickers (FALLBACK)",
                  "frozen potstickers(fallback)"):
            result, post = self._check(q)
            assert result["status"] == "updated", (q, result)
            assert post.call_args.kwargs["json"]["row_id"] == "manual:111"

    def test_fallback_tag_matches_no_plain_row(self):
        result, post = self._check("2 limes (fallback)")
        assert result["error"].startswith("No shopping list row matches") and post.call_count == 0

    def test_plain_text_check_off_is_unchanged(self):
        result, post = self._check("limes")
        assert post.call_args.kwargs["json"]["row_id"] == "gen:aaa"

    def test_a_row_text_that_looks_like_a_position_is_not_a_position(self):
        from lib.mcp_tools import set_shopping_item_checked
        doc = {"content_hash": "h", "rows": [{"id": "manual:1", "text": "7", "completed": False}]}
        with patch("lib.mcp_tools.requests.post") as post, \
                patch("lib.mcp_tools.get_saved_shopping_list", return_value=doc):
            post.return_value.json.return_value = {"rows": []}
            assert set_shopping_item_checked("w", "7")["status"] == "updated"

    def test_a_pasted_line_may_keep_its_checkbox(self):
        for pasted, row_id in (("- [ ] #2 frozen potstickers (fallback)", "manual:111"),
                               ("- [x] #3 frozen potstickers", "manual:222"),
                               ("-   [ ]   frozen potstickers (fallback)", "manual:111")):
            result, post = self._check(pasted)
            assert result["status"] == "updated", (pasted, result)
            assert post.call_args.kwargs["json"]["row_id"] == row_id

    def test_a_bare_handle_needs_the_list_version(self):
        result, post = self._check("#3")
        assert "list_version" in result["error"] and "#N" in result["error"] and post.call_count == 0
        result, post = self._check("#3", list_version="deadbeef")
        assert "changed" in result["error"] and post.call_count == 0
        result, post = self._check("#3", list_version="BBBBBBBB")
        assert post.call_args.kwargs["json"]["row_id"] == "manual:222"

    def test_a_stale_handle_with_text_is_refused_not_applied_to_another_row(self):
        shifted = dict(self.DOC, rows=[
            {"id": "gen:new", "text": "1 lb ground beef", "completed": False, "tag": None},
            *self.DOC["rows"]])
        for stale in ("#3 frozen potstickers", "#2 frozen potstickers (fallback)"):
            result, post = self._check(stale, doc=shifted)
            assert "list changed" in result["error"] and "read it again" in result["error"], result
            assert post.call_count == 0
        # a bare handle with the old version is refused too
        result, post = self._check("#3", doc=dict(shifted, content_hash="c" * 64),
                                   list_version="bbbbbbbb")
        assert "changed" in result["error"] and post.call_count == 0

    def test_the_tag_in_a_pasted_line_must_match_the_row(self):
        result, post = self._check("#3 frozen potstickers (fallback)")
        assert "list changed" in result["error"] and post.call_count == 0
        result, post = self._check("#2 frozen potstickers")
        assert "list changed" in result["error"] and post.call_count == 0

    def test_a_plain_row_whose_text_ends_in_the_tag_matches_exactly(self):
        doc = {"content_hash": "h", "rows": [
            {"id": "manual:g", "text": "garlic (fallback)", "completed": False, "tag": None},
            {"id": "manual:f", "text": "garlic", "completed": False, "tag": "fallback"}]}
        result, post = self._check("garlic (fallback)", doc=doc)
        assert post.call_args.kwargs["json"]["row_id"] == "manual:g"

    def test_identical_rows_without_ids_get_distinct_handles(self):
        doc = {"content_hash": "h", "rows": [
            {"text": "salt", "completed": False}, {"text": "salt", "completed": False}]}
        result, post = self._check("salt", doc=doc)
        assert [c["handle"] for c in result["candidates"]] == ["#1", "#2"]

    def test_get_shopping_list_prints_the_list_version(self):
        with patch("mcp_server._require_api", return_value=None), \
                patch("mcp_server._refresh_stale_living_list", return_value=None), \
                patch("mcp_server._get_saved_shopping_list", return_value=self.DOC):
            out = mcp_server.get_shopping_list("2026-W51")
        assert "list_version bbbbbbbb" in out.splitlines()[0]

    def test_check_off_tool_passes_the_version_and_documents_the_printed_line(self):
        seen = {}

        def fake(w, i, checked=True, list_version=None):
            seen.update(item=i, version=list_version)
            return {"status": "updated", "item": "x", "checked": True}
        with patch("mcp_server._require_api", return_value=None), \
                patch("mcp_server._refresh_stale_living_list", return_value=None), \
                patch("mcp_server._set_shopping_item_checked", side_effect=fake):
            mcp_server.check_off_shopping_item("#3", list_version="bbbbbbbb", week="2026-W51")
        assert seen == {"item": "#3", "version": "bbbbbbbb"}
        doc = mcp_server.check_off_shopping_item.__doc__
        assert "copy" in doc.lower() and "list_version" in doc

    def test_get_shopping_list_prints_handles_and_keeps_the_tag(self):
        with patch("mcp_server._require_api", return_value=None), \
                patch("mcp_server._refresh_stale_living_list", return_value=None), \
                patch("mcp_server._get_saved_shopping_list", return_value=self.DOC):
            out = mcp_server.get_shopping_list("2026-W51")
        assert "- [ ] #2 frozen potstickers (fallback)" in out
        assert "- [ ] #3 frozen potstickers" in out
        assert "- [x] #1 2 limes" in out
        assert out.index("#2") < out.index("#1")  # unchecked still print first

    def test_check_off_error_lists_candidates_with_handles(self):
        with patch("mcp_server._require_api", return_value=None), \
                patch("mcp_server._refresh_stale_living_list", return_value=None), \
                patch("mcp_server._set_shopping_item_checked",
                      side_effect=lambda w, i, checked=True, list_version=None: self._check(i, checked)[0]):
            out = mcp_server.check_off_shopping_item("frozen potstickers", week="2026-W51")
        assert "#2 frozen potstickers (fallback)" in out and "#3 frozen potstickers" in out
        assert "#N" in mcp_server.check_off_shopping_item.__doc__
        assert "#N" in mcp_server.get_shopping_list.__doc__


class TestHttpSurface:
    @pytest.fixture
    def client(self, tmp_path):
        set_passphrase(tmp_path, "correct horse battery")
        _, _, app = build_app(PUBLIC, 8765, tmp_path)
        with TestClient(app, base_url=PUBLIC) as c:
            yield c

    def test_mcp_requires_bearer(self, client):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={"Accept": "application/json, text/event-stream"})
        assert r.status_code == 401
        assert "resource_metadata" in r.headers.get("www-authenticate", "")

    def test_bad_bearer_refused(self, client):
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={"Authorization": "Bearer nope",
                                 "Accept": "application/json, text/event-stream"})
        assert r.status_code == 401

    def test_metadata_advertises_issuer_and_registration(self, client):
        meta = client.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"].rstrip("/") == PUBLIC
        assert meta["registration_endpoint"] == f"{PUBLIC}/register"
        assert "S256" in meta["code_challenge_methods_supported"]
        prm = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert prm["resource"] == f"{PUBLIC}/mcp"

    def test_register_rejects_foreign_redirect(self, client):
        r = client.post("/register", json={"redirect_uris": ["https://evil.example/cb"],
                                           "token_endpoint_auth_method": "none"})
        assert r.status_code == 400

    def test_login_page_cannot_be_framed(self, client):
        r = client.get("/login?request=unknown")
        assert r.status_code == 400 and r.headers["x-frame-options"] == "DENY"

    @staticmethod
    def _token(provider):
        from tests.test_mcp_oauth import _signed_in
        return _signed_in(provider)[1].access_token

    def test_valid_token_lists_tools(self, tmp_path):
        set_passphrase(tmp_path, "correct horse battery")
        _, provider, app = build_app(PUBLIC, 8765, tmp_path)
        with TestClient(app, base_url=PUBLIC) as c:
            r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                       headers={"Authorization": f"Bearer {self._token(provider)}",
                                "Accept": "application/json, text/event-stream"})
        assert r.status_code == 200
        assert {t["name"] for t in r.json()["result"]["tools"]} == READ_ONLY | WRITES

    def test_foreign_host_refused_even_with_token(self, tmp_path):
        set_passphrase(tmp_path, "correct horse battery")
        _, provider, app = build_app(PUBLIC, 8765, tmp_path)
        with TestClient(app, base_url="https://attacker.example") as c:
            r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                       headers={"Authorization": f"Bearer {self._token(provider)}",
                                "Accept": "application/json, text/event-stream"})
        assert r.status_code == 421

    def test_public_url_must_be_origin(self, tmp_path):
        with pytest.raises(SystemExit):
            build_app(PUBLIC + "/mcp", 8765, tmp_path)


class TestExtract:
    @patch("mcp_server._require_api", return_value=None)
    @patch("mcp_server._extract_recipe", return_value={"status": "success", "recipe": "Soup"})
    def test_fast_extract_reports_saved(self, *_):
        assert mcp_server.extract_recipe("https://x") == "Recipe saved: Soup"

    @patch("mcp_server._require_api", return_value=None)
    def test_slow_extract_returns_still_running(self, _, monkeypatch):
        import threading
        gate = threading.Event()
        monkeypatch.setattr(mcp_server, "EXTRACT_WAIT_S", 0.05)
        monkeypatch.setattr(mcp_server, "_extract_recipe", lambda url: gate.wait(2) or {"status": "success", "recipe": "x"})
        assert "Still extracting" in mcp_server.extract_recipe("https://x")
        gate.set()

    @patch("mcp_server._require_api", return_value=None)
    @patch("mcp_server._extract_recipe", return_value={"status": "exists", "recipe": "Soup"})
    def test_existing_recipe_is_not_reported_as_saved(self, *_):
        out = mcp_server.extract_recipe("https://x")
        assert "already in the library: Soup" in out
        assert "saved" not in out.lower().replace("nothing new was saved", "")

    @patch("mcp_server._require_api", return_value=None)
    @patch("mcp_server._extract_recipe", return_value={"status": "error", "message": "FutureWarning: You are using Python"})
    def test_warning_only_reads_as_probably_duplicate(self, *_):
        assert "already" in mcp_server.extract_recipe("https://x")


class TestIssuerExactness:
    """RFC 8414 §3.3: the metadata issuer must equal the issuer the client derived.

    Clients that skip protected-resource metadata derive the issuer from the MCP
    URL's origin — no trailing slash. Pydantic's AnyHttpUrl appends one, and
    claude.ai stops at that mismatch and reports the server as unreachable.
    """

    @pytest.fixture
    def client(self, tmp_path):
        _, _, app = build_app(PUBLIC, 8765, tmp_path)
        with TestClient(app, base_url=PUBLIC) as c:
            yield c

    def test_authorization_server_issuer_is_bare_origin(self, client):
        assert client.get("/.well-known/oauth-authorization-server").json()["issuer"] == PUBLIC

    def test_protected_resource_names_same_issuer(self, client):
        prm = client.get("/.well-known/oauth-protected-resource/mcp").json()
        assert prm["authorization_servers"] == [PUBLIC]
        assert prm["resource"] == f"{PUBLIC}/mcp"

    def test_other_metadata_untouched(self, client):
        meta = client.get("/.well-known/oauth-authorization-server").json()
        assert meta["token_endpoint"] == f"{PUBLIC}/token"
        assert meta["registration_endpoint"] == f"{PUBLIC}/register"


class TestRequestLog:
    def test_one_line_per_request_without_query(self, tmp_path, caplog):
        import logging
        _, _, app = build_app(PUBLIC, 8765, tmp_path)
        with caplog.at_level(logging.INFO, logger="kitchenos.mcp_remote.access"), \
                TestClient(app, base_url=PUBLIC) as c:
            c.get("/login?request=SECRET123", headers={"User-Agent": "Claude-User/1.0"})
        lines = [r.getMessage() for r in caplog.records if r.name == "kitchenos.mcp_remote.access"]
        assert len(lines) == 1
        assert "GET /login 400" in lines[0] and "Claude-User/1.0" in lines[0]
        assert "SECRET123" not in lines[0]


class TestBrowserSignIn:
    """Claude's servers call 443; the owner's browser signs in on :10000 (443 is Caddy at home)."""
    ORIGIN = "https://kitchen.example.ts.net"

    def test_default_browser_origin(self):
        from remote_mcp_server import browser_url_for
        assert browser_url_for(self.ORIGIN) == self.ORIGIN + ":10000"
        assert browser_url_for(self.ORIGIN + ":10000/") == self.ORIGIN + ":10000"

    @pytest.fixture
    def built(self, tmp_path):
        set_passphrase(tmp_path, "correct horse battery")
        return build_app(self.ORIGIN, 8765, tmp_path)

    def test_metadata_splits_browser_and_server_endpoints(self, built):
        with TestClient(built[2], base_url=self.ORIGIN) as c:
            meta = c.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"] == self.ORIGIN
        assert meta["authorization_endpoint"] == self.ORIGIN + ":10000/authorize"
        assert meta["token_endpoint"] == self.ORIGIN + "/token"
        assert meta["registration_endpoint"] == self.ORIGIN + "/register"

    def test_authorize_sends_browser_to_10000_login(self, built):
        from tests.test_mcp_oauth import _client, _params, run
        provider = built[1]
        client = _client()
        run(provider.register_client(client))
        assert run(provider.authorize(client, _params())).startswith(self.ORIGIN + ":10000/login?request=")

    def test_login_page_served_on_browser_host(self, built):
        with TestClient(built[2], base_url=self.ORIGIN + ":10000") as c:
            r = c.get("/login?request=unknown")
        assert r.status_code == 400 and r.headers["x-frame-options"] == "DENY"

    def test_browser_url_must_be_origin(self, tmp_path):
        with pytest.raises(SystemExit):
            build_app(self.ORIGIN, 8765, tmp_path, browser_url=self.ORIGIN + ":10000/x")


def test_only_delete_style_food_log_tools_are_destructive():
    tools = _tools(mcp_server.mcp)
    assert tools["delete_food_log_entry"].annotations.destructiveHint is True
    for name in ("log_food", "update_food_log_entry", "log_water", "add_food_log_note"):
        assert tools[name].annotations.readOnlyHint is False
        assert tools[name].annotations.destructiveHint is False
