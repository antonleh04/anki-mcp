from __future__ import annotations

import shutil
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from anki.collection import Collection
from anki.sync import SyncOutput
from anki.sync_pb2 import SyncAuth

from anki_mcp import cli, notes
from anki_mcp.config import Settings
from anki_mcp.errors import SetupError, SyncAbortedError

from .conftest import NOTE_TYPE, N

quiet = lambda *_a, **_k: None  # noqa: E731


# --- download --------------------------------------------------------------------


@pytest.fixture
def remote(tmp_path):
    """Simulated server-side collection with one Basic note."""
    path = tmp_path / "remote" / "collection.anki2"
    path.parent.mkdir()
    c = Collection(str(path))
    notes.add_notes(c, notes.Scope(), "Basic", "Default", [notes.NoteInput({"Front": "remote", "Back": "n"})])
    c.close()
    return path


def fake_downloader(remote_path):
    def download(col, auth):
        download.calls.append(auth.hkey)
        col.close()
        shutil.copy(remote_path, col.path)
        col.reopen()

    download.calls = []
    return download


@pytest.fixture
def fresh_store(make_store, tmp_path):
    def _make(*results):
        store, syncer = make_store(*results)
        store.collection_path = tmp_path / "fresh" / "collection.anki2"
        return store, syncer

    return _make


def note_count(path):
    c = Collection(str(path))
    try:
        return c.note_count()
    finally:
        c.close()


@pytest.mark.parametrize("required", [SyncOutput.FULL_DOWNLOAD, SyncOutput.FULL_SYNC])
def test_fresh_download(fresh_store, remote, required):
    store, _ = fresh_store(required)
    dl = fake_downloader(remote)
    cli.download(store, downloader=dl, out=quiet)
    assert dl.calls == ["test-hkey"]
    assert note_count(store.collection_path) == 1


def test_upload_required_aborts(fresh_store, remote):
    store, _ = fresh_store(SyncOutput.FULL_UPLOAD)
    dl = fake_downloader(remote)
    with pytest.raises(SyncAbortedError, match="never uploads"):
        cli.download(store, downloader=dl, out=quiet)
    assert dl.calls == []


def test_non_empty_local_copy_is_never_overwritten(make_store, col_path, remote):
    c = Collection(str(col_path))
    notes.add_notes(c, notes.Scope(), NOTE_TYPE, "D", [N("casa", "Haus")])
    c.close()
    store, _ = make_store(SyncOutput.FULL_SYNC)
    dl = fake_downloader(remote)
    with pytest.raises(SyncAbortedError, match="not empty"):
        cli.download(store, downloader=dl, out=quiet)
    assert dl.calls == [] and note_count(col_path) == 1


def test_redownload_backs_up_old_copy(make_store, col_path, remote):
    store, _ = make_store(SyncOutput.FULL_DOWNLOAD)
    dl = fake_downloader(remote)
    cli.download(store, redownload=True, downloader=dl, out=quiet)
    assert len(dl.calls) == 1
    assert len(list((col_path.parent / "backups").glob("collection-*.anki2"))) == 1


def test_already_in_sync_does_not_download(make_store):
    store, syncer = make_store(SyncOutput.NO_CHANGES)
    dl = fake_downloader(None)
    cli.download(store, downloader=dl, out=quiet)
    assert dl.calls == [] and syncer.calls == 1


def test_real_full_download_never_uploads():
    col = MagicMock()
    cli.real_full_download(col, auth="AUTH")
    col.full_upload_or_download.assert_called_once_with(auth="AUTH", server_usn=None, upload=False)


# --- create-note-type ------------------------------------------------------------


def test_create_note_type_syncs(make_store, col_path):
    store, syncer = make_store()
    cli.create_note_type(store, "Spanish", ["Spanish", "German", "Info"], reverse=True, out=quiet)
    assert syncer.calls == 2
    c = Collection(str(col_path))
    assert c.models.by_name("Spanish") is not None
    c.close()


def test_create_note_type_full_sync_after_is_reported(make_store):
    store, _ = make_store(SyncOutput.NO_CHANGES, SyncOutput.FULL_UPLOAD)
    with pytest.raises(SyncAbortedError, match="desktop app"):
        cli.create_note_type(store, "Spanish", ["A", "B"], reverse=False, out=quiet)


# --- env / login / setup ---------------------------------------------------------


def test_set_env_var_replaces_and_keeps_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MCP_BEARER_TOKEN=abc\nANKI_HKEY=\n# comment\n")
    cli.set_env_var(env, "ANKI_HKEY", "new")
    assert env.read_text() == "MCP_BEARER_TOKEN=abc\nANKI_HKEY=new\n# comment\n"
    cli.set_env_var(env, "OTHER", "x")
    assert env.read_text().endswith("OTHER=x\n")
    assert oct(env.stat().st_mode & 0o777) == "0o600"


def test_set_env_var_refuses_directory(tmp_path):
    (tmp_path / ".env").mkdir()
    with pytest.raises(SetupError, match="directory"):
        cli.set_env_var(tmp_path / ".env", "A", "b")


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path / "data",
        env_file=tmp_path / ".env",
        bearer_token="",
        hkey="",
        sync_endpoint=None,
        allowed_note_types=None,
        public_host="",
        allow_token_in_path=False,
        host="0.0.0.0",
        port=8000,
    )


def test_login_stores_only_hkey(settings, monkeypatch):
    seen = {}

    def fake_login(self, username, password, endpoint):
        seen.update(username=username, endpoint=endpoint)
        return SyncAuth(hkey="HKEY123", endpoint="https://sync9.example/")

    monkeypatch.setattr(Collection, "sync_login", fake_login)
    hkey = cli.login(settings, ask=lambda _: "me@example.com", ask_secret=lambda _: "secret-pw", out=quiet)
    assert hkey == "HKEY123" and seen["username"] == "me@example.com"
    env = settings.env_file.read_text()
    assert "ANKI_HKEY=HKEY123" in env and "secret-pw" not in env
    assert "secret-pw" not in (settings.data_dir / "sync_state.json").read_text()


def test_login_uses_custom_endpoint(settings, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        Collection, "sync_login", lambda self, u, p, endpoint: seen.update(e=endpoint) or SyncAuth(hkey="h")
    )
    cli.login(replace(settings, sync_endpoint="https://my.server/"), ask=lambda _: "u", ask_secret=lambda _: "p", out=quiet)
    assert seen["e"] == "https://my.server/"


def test_setup_generates_token_logs_in_and_downloads(settings):
    calls = []

    def fake_login(s, out):
        calls.append(("login", len(s.bearer_token)))
        return "HKEY"

    def fake_download(store, out):
        calls.append(("download", store.hkey))

    lines = []
    cli.setup(settings, out=lines.append, login_fn=fake_login, download_fn=fake_download)
    env = settings.env_file.read_text()
    token = next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("MCP_BEARER_TOKEN="))
    assert len(token) >= 40
    assert calls == [("login", len(token)), ("download", "HKEY")]
    assert f"Bearer {token}" in "\n".join(lines)
    assert "https://<your-domain>/mcp" in "\n".join(lines)
    lines.clear()
    cli.setup(replace(settings, public_host="anki.example.com", bearer_token=token, hkey="H"),
              out=lines.append, login_fn=fake_login, download_fn=lambda *a, **k: None)
    assert "https://anki.example.com/mcp" in "\n".join(lines)


def test_setup_is_idempotent(settings):
    settings.data_dir.mkdir()
    (settings.data_dir / "collection.anki2").touch()
    s = replace(settings, bearer_token="x" * 40, hkey="HKEY")
    fail = lambda *a, **k: pytest.fail("should not be called")  # noqa: E731
    cli.setup(s, out=quiet, login_fn=fail, download_fn=fail)
    assert "x" * 40 not in settings.env_file.read_text()  # existing token not rewritten
