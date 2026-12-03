"""Saved default Reminders list: storage, send behaviour and MCP tools."""

from unittest.mock import patch

import pytest

import api_server
import mcp_server
from lib import inventory_db as db, paths
from lib.apple_integration import store
from lib.shopping_note import save_shopping_note

BASE = "/api/apple-integration"
DEFAULT = BASE + "/defaults/shopping"
OWNER = "00000000-0000-4000-8000-000000000001"
WEEK = "2026-W49"
LISTS = [
    {"id": "list-g", "title": "Grocery"},
    {"id": "list-k", "title": "KitchenOS Shopping"},
]


@pytest.fixture
def client(tmp_db, tmp_vault, monkeypatch):
    monkeypatch.setenv("KITCHENOS_API_TOKEN", "test-secret")
    monkeypatch.setattr(
        "lib.reminders.add_to_reminders",
        lambda *a, **k: pytest.fail("native mode ran AppleScript"),
    )
    with api_server.app.test_client() as client:
        register(client, LISTS)
        paths.shopping_lists_dir().mkdir(parents=True, exist_ok=True)
        amount = {"amount": 2, "unit": "whole"}
        save_shopping_note(
            WEEK, [{"item": "lime", "needed": amount, "to_buy": amount}], []
        )
        yield client


def register(client, lists):
    response = client.post(
        BASE + "/owner",
        json={"owner_id": OWNER, "destinations": {"shopping": lists}},
    )
    assert response.status_code == 200, response.json
    return response.json["context"]


def put(client, **body):
    return client.put(DEFAULT, json=body)


def send(client, week=WEEK):
    return client.post("/send-to-reminders", json={"week": week})


def scopes(client):
    return {
        s["week"]: (s["destination_id"], s["status"])
        for s in client.get(BASE + "/status").json["scopes"]
    }


# --- storage -------------------------------------------------------------


def test_no_default_until_set(client):
    assert client.get(BASE + "/status").json["defaults"] == {}


@pytest.mark.parametrize(
    "body", [{"destination_id": "list-k"}, {"title": " kitchenos shopping "}]
)
def test_default_set_by_id_or_name(client, body):
    response = put(client, **body)
    assert response.status_code == 200, response.json
    assert response.json["default"] == LISTS[1]
    assert client.get(BASE + "/status").json["defaults"] == {"shopping": LISTS[1]}


def test_default_can_be_cleared(client):
    put(client, destination_id="list-k")
    assert put(client, destination_id=None).json["default"] is None
    assert client.get(BASE + "/status").json["defaults"] == {}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"destination_id": "nope"},
        {"title": "Nope"},
        {"title": 3},
        {"title": ""},
        {"title": "Grocery", "destination_id": "list-g"},
        {"destination_id": "list-g", "extra": 1},
    ],
)
def test_invalid_default_is_rejected_and_keeps_the_old_one(client, body):
    put(client, destination_id="list-k")
    assert put(client, **body).status_code == 400
    assert client.get(BASE + "/status").json["defaults"]["shopping"] == LISTS[1]


def test_duplicate_names_need_an_id(client):
    register(client, LISTS + [{"id": "list-g2", "title": "Grocery"}])
    response = put(client, title="Grocery")
    assert response.status_code == 400 and "more than one" in response.json["error"]
    assert put(client, destination_id="list-g2").status_code == 200


def test_only_shopping_has_a_default(client):
    response = client.put(BASE + "/defaults/cooking", json={"destination_id": "list-k"})
    assert response.status_code == 400


def test_default_follows_a_renamed_list(client):
    put(client, destination_id="list-k")
    register(client, [{"id": "list-k", "title": "Food"}])
    assert client.get(BASE + "/status").json["defaults"]["shopping"]["title"] == "Food"


def test_remote_default_change_requires_token(client):
    remote = {"environ_base": {"REMOTE_ADDR": "100.64.0.5"}}
    assert client.put(DEFAULT, json={"title": "Grocery"}, **remote).status_code == 401


# --- sending -------------------------------------------------------------


def test_send_without_default_returns_list_names_and_writes_nothing(client):
    response = send(client)
    assert response.status_code == 200
    assert response.json["success"] is False
    assert response.json["needs_list"] is True
    assert response.json["lists"] == ["Grocery", "KitchenOS Shopping"]
    assert response.json["queued"] == response.json["delivered"] == 0
    assert scopes(client) == {} and not store.list_items()


def test_send_uses_default_for_a_new_week(client):
    put(client, destination_id="list-k")
    response = send(client)
    assert response.status_code == 200, response.json
    assert response.json["success"] and response.json["queued"] == 1
    assert response.json["list"] == "KitchenOS Shopping"
    assert scopes(client) == {WEEK: ("list-k", "active")}
    assert [o.destination_id for o in store.pending_operations()] == ["list-k"]


def test_repeat_send_does_not_duplicate(client):
    put(client, destination_id="list-k")
    send(client)
    assert send(client).json["queued"] == 1
    assert len(store.pending_operations()) == 1


def test_week_pick_beats_default(client):
    put(client, destination_id="list-k")
    client.put(
        f"{BASE}/scopes/shopping/{WEEK}",
        json={
            "domain": "shopping",
            "week": WEEK,
            "destination_id": "list-g",
            "state": "active",
            "expected_revision": 0,
        },
    )
    response = send(client)
    assert response.json["list"] == "Grocery"
    assert scopes(client) == {WEEK: ("list-g", "active")}


def test_changing_default_leaves_sent_weeks_alone(client):
    put(client, destination_id="list-k")
    send(client)
    put(client, destination_id="list-g")
    send(client)
    assert scopes(client) == {WEEK: ("list-k", "active")}


def test_deleted_default_list_asks_again(client):
    put(client, destination_id="list-k")
    register(client, LISTS[:1])
    response = send(client)
    assert response.status_code == 200 and response.json["needs_list"] is True
    assert "KitchenOS Shopping" in response.json["error"]
    assert response.json["lists"] == ["Grocery"] and scopes(client) == {}


def test_archived_week_is_not_revived_by_default(client):
    put(client, destination_id="list-k")
    send(client)
    client.put(
        f"{BASE}/scopes/shopping/{WEEK}",
        json={
            "domain": "shopping",
            "week": WEEK,
            "destination_id": "list-k",
            "state": "archived",
            "expected_revision": 1,
        },
    )
    assert send(client).status_code == 409
    assert scopes(client) == {WEEK: ("list-k", "archived")}


@pytest.mark.parametrize("state", ["paused", "disconnected"])
def test_inactive_bridge_reports_instead_of_activating(client, state):
    put(client, destination_id="list-k")
    if state == "paused":
        client.put(BASE + "/settings", json={"paused": True, "expected_revision": 1})
    else:
        context = register(client, LISTS)
        client.delete(BASE + "/owner", json={"context": context})
    response = send(client)
    assert response.status_code == 409 and state in response.json["error"]
    assert scopes(client) == {}


def test_unavailable_source_does_not_activate_the_week(client):
    put(client, destination_id="list-k")
    assert send(client, "2026-W50").status_code == 409
    assert scopes(client) == {}


def test_prep_still_needs_an_explicit_week(client):
    put(client, destination_id="list-k")
    response = client.post("/api/prep/reminders", json={"week": WEEK})
    assert response.status_code == 409
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM apple_scopes").fetchone()


# --- MCP -----------------------------------------------------------------


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(mcp_server, "_require_api", lambda: None)


def test_mcp_send_reports_queued_native_items(api):
    result = {"success": True, "native": True, "queued": 3, "items_sent": 0,
              "list": "KitchenOS Shopping"}
    with patch("mcp_server._send_to_reminders", return_value=result):
        out = mcp_server.send_to_reminders(WEEK)
    assert "3" in out and "KitchenOS Shopping" in out and "not yet confirmed" in out


def test_mcp_send_reports_nothing_pending(api):
    result = {"success": True, "native": True, "queued": 0, "items_sent": 0,
              "list": "KitchenOS Shopping"}
    with patch("mcp_server._send_to_reminders", return_value=result):
        assert "up to date" in mcp_server.send_to_reminders(WEEK)


def test_mcp_send_still_reports_legacy_result(api):
    result = {"success": True, "items_sent": 4, "items_skipped": 1}
    with patch("mcp_server._send_to_reminders", return_value=result):
        assert "Sent 4 items" in mcp_server.send_to_reminders(WEEK)


def test_mcp_send_without_default_lists_names(api):
    result = {"success": False, "needs_list": True, "error": "No default Reminders list is set.",
              "lists": ["Grocery", "KitchenOS Shopping"]}
    with patch("mcp_server._send_to_reminders", return_value=result):
        out = mcp_server.send_to_reminders(WEEK)
    assert "- Grocery" in out and "- KitchenOS Shopping" in out
    assert "set_default_reminders_list" in out and not out.startswith("Error")


def test_mcp_get_default(api):
    status = {"defaults": {"shopping": LISTS[1]}, "destinations": {"shopping": LISTS}}
    with patch("mcp_server._apple_integration_status", return_value=status):
        out = mcp_server.get_default_reminders_list()
    assert "Default Reminders list: KitchenOS Shopping" in out and "- Grocery" in out


def test_mcp_get_default_when_unset(api):
    status = {"defaults": {}, "destinations": {"shopping": LISTS}}
    with patch("mcp_server._apple_integration_status", return_value=status):
        out = mcp_server.get_default_reminders_list()
    assert "No default" in out and "- Grocery" in out


def test_mcp_set_default(api):
    with patch("mcp_server._set_default_reminders_list",
               return_value={"default": LISTS[0]}) as call:
        out = mcp_server.set_default_reminders_list("grocery")
    call.assert_called_once_with("grocery")
    assert "Grocery" in out


def test_mcp_set_default_reports_error(api):
    with patch("mcp_server._set_default_reminders_list", return_value={"error": "No list"}):
        assert mcp_server.set_default_reminders_list("x") == "Error: No list"


def test_mcp_helper_puts_the_title():
    from lib import mcp_tools

    with patch("lib.mcp_tools.requests.put") as call:
        call.return_value.json.return_value = {"default": LISTS[0]}
        mcp_tools.set_default_reminders_list("Grocery")
    assert call.call_args.args[0].endswith(DEFAULT)
    assert call.call_args.kwargs["json"] == {"title": "Grocery"}


# --- unreadable lists must not look like success ---------------------------


def break_note():
    path = paths.shopping_lists_dir() / (WEEK + ".md")
    path.write_text(path.read_text().replace("kitchenos-shopping-v3:", "kitchenos-shopping-v3:!"))


def test_unreadable_list_is_not_activated_by_default(client):
    put(client, destination_id="list-k")
    break_note()
    response = send(client)
    assert response.status_code == 409 and response.json["success"] is False
    assert scopes(client) == {}


def test_unreadable_list_in_an_active_week_is_reported(client):
    put(client, destination_id="list-k")
    send(client)
    break_note()
    response = send(client)
    assert response.status_code == 409 and response.json["success"] is False
