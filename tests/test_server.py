from __future__ import annotations

import json
from dataclasses import replace

import pytest
from anki.sync import SyncOutput
from starlette.testclient import TestClient

from anki_mcp.auth import BearerAuthMiddleware
from anki_mcp.config import Settings
from anki_mcp.server import create_app

from .conftest import NOTE_TYPE

TOKEN = "t" * 32
HOST = "anki.example.test"
BASE = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
AUTH = {**BASE, "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        env_file=tmp_path / ".env",
        bearer_token=TOKEN,
        hkey="test-hkey",
        sync_endpoint=None,
        allowed_note_types=None,
        public_host=HOST,
        allow_token_in_path=False,
        host="0.0.0.0",
        port=8000,
    )


@pytest.fixture
def client_for(make_store, settings):
    clients = []

    def _make(*sync_results, **overrides):
        store, syncer = make_store(*sync_results)
        cl = TestClient(create_app(replace(settings, **overrides), store), base_url=f"http://{HOST}")
        cl.__enter__()
        clients.append(cl)
        return cl, syncer

    yield _make
    for cl in clients:
        cl.__exit__(None, None, None)


def rpc(cl, method, params=None, headers=AUTH, path="/mcp", url=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return cl.post(url or path, headers=headers, json=body)


def call(cl, name, args=None):
    r = rpc(cl, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    text = res["content"][0]["text"]
    return res["isError"], (text if res["isError"] else json.loads(text))


# --- auth ------------------------------------------------------------------------


def test_rejects_missing_and_wrong_token(client_for):
    cl, syncer = client_for()
    assert rpc(cl, "tools/list", headers=BASE).status_code == 401
    assert rpc(cl, "tools/list", headers={**BASE, "Authorization": "Bearer wrong"}).status_code == 401
    assert rpc(cl, "tools/list", headers={**BASE, "Authorization": TOKEN}).status_code == 401
    assert cl.get("/", headers=AUTH).status_code == 404
    assert syncer.calls == 0


def test_accepts_header(client_for):
    cl, _ = client_for()
    r = rpc(cl, "tools/list")
    assert r.status_code == 200
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(tools) == {"list_note_types", "add_notes", "search_notes", "update_note", "delete_notes"}
    for name in ("update_note", "delete_notes"):
        assert tools[name]["annotations"]["destructiveHint"] is True
    assert tools["add_notes"]["annotations"]["destructiveHint"] is False


def test_token_in_path_is_off_by_default(client_for):
    cl, syncer = client_for()
    assert rpc(cl, "tools/list", path=f"/mcp/{TOKEN}", headers=BASE).status_code == 404
    assert syncer.calls == 0


def test_token_in_path_when_enabled(client_for):
    cl, _ = client_for(allow_token_in_path=True)
    assert rpc(cl, "tools/list", path=f"/mcp/{TOKEN}", headers=BASE).status_code == 200
    assert rpc(cl, "tools/list", path="/mcp/wrong", headers=BASE).status_code == 404


def test_host_check_only_with_public_host(client_for):
    cl, _ = client_for()
    assert rpc(cl, "tools/list", url="http://evil.example/mcp").status_code in (400, 421)
    cl, _ = client_for(public_host="")
    assert rpc(cl, "tools/list", url="http://anything.example/mcp").status_code == 200


def test_short_token_refused():
    with pytest.raises(ValueError, match="setup"):
        BearerAuthMiddleware(lambda *a: None, "short")


# --- tools over HTTP -------------------------------------------------------------


def test_full_workflow(client_for):
    cl, _ = client_for()
    err, res = call(cl, "list_note_types")
    assert not err and any(n["name"] == NOTE_TYPE for n in res["note_types"])

    err, res = call(
        cl,
        "add_notes",
        {
            "note_type": NOTE_TYPE,
            "deck": "Spanish::Vocab",
            "notes": [
                {"fields": {"Word": "la casa", "Meaning": "the house"}},
                {"fields": {"Word": "el perro", "Meaning": "the dog"}, "tags": ["animals"]},
            ],
            "tags": ["2026-11-20"],
        },
    )
    assert not err and len(res["added"]) == 2, res
    assert res["sync"]["after"]["status"] == "NO_CHANGES"

    err, res = call(cl, "add_notes", {"note_type": NOTE_TYPE, "deck": "Spanish::Vocab",
                                      "notes": [{"fields": {"Word": "La Casa", "Meaning": "x"}}]})
    assert not err and res["added"] == [] and res["duplicates"][0]["existing_fields"]["Meaning"] == "the house"

    err, res = call(cl, "search_notes", {"query": "tag:animals"})
    assert res["total"] == 1 and "after" not in res["sync"]
    nid = res["results"][0]["note_id"]
    assert res["results"][0]["tags"] == ["2026-11-20", "animals"]

    err, res = call(cl, "update_note", {"note_id": nid, "fields": {"Example": "El perro ladra."}})
    assert not err and res["after"]["fields"]["Example"] == "El perro ladra."

    err, res = call(cl, "delete_notes", {"note_ids": [nid]})
    assert not err and res["deleted"][0]["fields"]["Word"] == "el perro"

    err, res = call(cl, "search_notes", {"query": "deck:Spanish::Vocab"})
    assert res["total"] == 1


def test_scope_from_settings(client_for):
    cl, _ = client_for(allowed_note_types=frozenset({NOTE_TYPE}))
    err, res = call(cl, "list_note_types")
    assert [n["name"] for n in res["note_types"]] == [NOTE_TYPE]
    err, text = call(cl, "add_notes", {"note_type": "Basic", "deck": "D", "notes": [{"fields": {"Front": "x"}}]})
    assert err and "not found" in text


def test_sync_conflict_is_reported_as_tool_error(client_for):
    cl, _ = client_for(SyncOutput.FULL_SYNC)
    err, text = call(cl, "add_notes", {"note_type": NOTE_TYPE, "deck": "D", "notes": [{"fields": {"Word": "x"}}]})
    assert err and "FULL sync" in text
    err, res = call(cl, "search_notes", {"query": f"note:{NOTE_TYPE}"})
    assert res["total"] == 0


def test_validation_error_is_tool_error(client_for):
    cl, syncer = client_for()
    err, text = call(cl, "add_notes", {"note_type": NOTE_TYPE, "deck": "D", "notes": [{"fields": {"Nope": "x"}}]})
    assert err and "Unknown fields" in text
    assert syncer.calls == 1  # pre-sync only, no post-sync
