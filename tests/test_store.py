from __future__ import annotations

import threading
import time

import pytest
from anki.collection import Collection
from anki.sync import SyncOutput

from anki_mcp import notes
from anki_mcp.notes import Scope
from anki_mcp.errors import PostSyncError, SetupError, SyncAbortedError

from .conftest import NOTE_TYPE, N

TAG = "2026-11-28"


def _add(c):
    return notes.add_notes(c, Scope(), NOTE_TYPE, "Deck", [N("casa", "Haus")], tags=[TAG])


def _count(col_path):
    c = Collection(str(col_path))
    try:
        return notes.search_notes(c, Scope(), f"note:{NOTE_TYPE}")["total"]
    finally:
        c.close()


def test_write_syncs_before_and_after(make_store, col_path):
    store, syncer = make_store()
    result, sync = store.run(_add, write=True)
    assert syncer.calls == 2
    assert sync == {"before": {"status": "NO_CHANGES"}, "after": {"status": "NO_CHANGES"}}
    assert len(result["added"]) == 1
    assert _count(col_path) == 1


def test_read_syncs_only_before(make_store):
    store, syncer = make_store()
    _, sync = store.run(lambda c: notes.search_notes(c, Scope(), ""), write=False)
    assert syncer.calls == 1 and "after" not in sync


@pytest.mark.parametrize(
    "required", [SyncOutput.FULL_SYNC, SyncOutput.FULL_UPLOAD, SyncOutput.FULL_DOWNLOAD]
)
def test_full_sync_before_change_aborts_without_changes(make_store, col_path, required):
    store, syncer = make_store(required)
    called = False

    def fn(c):
        nonlocal called
        called = True
        return _add(c)

    with pytest.raises(SyncAbortedError, match="FULL sync"):
        store.run(fn, write=True)
    assert called is False
    assert syncer.calls == 1
    assert _count(col_path) == 0


def test_network_error_before_change_aborts(make_store, col_path):
    store, _ = make_store(RuntimeError("no connection"))
    with pytest.raises(SyncAbortedError, match="no connection"):
        store.run(_add, write=True)
    assert _count(col_path) == 0


def test_conflict_after_change_reports_local_only(make_store, col_path):
    store, _ = make_store(SyncOutput.NO_CHANGES, SyncOutput.FULL_SYNC)
    with pytest.raises(PostSyncError, match="LOCALLY") as exc:
        store.run(_add, write=True)
    assert "casa" in str(exc.value)
    assert _count(col_path) == 1


def test_validation_error_skips_post_sync(make_store):
    store, syncer = make_store()
    with pytest.raises(Exception):
        store.run(lambda c: notes.add_notes(c, Scope(), NOTE_TYPE, "Deck", []), write=True)
    assert syncer.calls == 1


def test_default_endpoint_for_self_hosted_server(make_store):
    store, syncer = make_store()
    store.default_endpoint = "https://anki.example/sync/"
    store.run(lambda c: None, write=False)
    assert syncer.last_auth.endpoint == "https://anki.example/sync/"


def test_new_endpoint_is_persisted(make_store):
    store, syncer = make_store()
    syncer.new_endpoint = "https://sync5.ankiweb.net/"
    store.run(lambda c: None, write=False)
    assert store.sync_state.endpoint() == "https://sync5.ankiweb.net/"
    assert store.auth().endpoint == "https://sync5.ankiweb.net/"


def test_server_message_is_passed_on(make_store):
    store, _ = make_store()
    store.syncer = lambda c, a: SyncOutput(required=SyncOutput.NO_CHANGES, server_message="Wartung")
    _, sync = store.run(lambda c: None, write=False)
    assert sync["before"]["server_message"] == "Wartung"


def test_missing_hkey(make_store):
    store, syncer = make_store(hkey="")
    with pytest.raises(SetupError, match="setup"):
        store.run(lambda c: None, write=False)


def test_missing_collection(make_store, col_path):
    store, _ = make_store()
    store.collection_path = col_path.with_name("fehlt.anki2")
    with pytest.raises(SetupError, match="setup"):
        store.run(lambda c: None, write=False)
    assert not store.collection_path.exists()


def test_parallel_calls_are_serialized(make_store):
    store, _ = make_store()
    active = 0
    max_active = 0
    guard = threading.Lock()

    def fn(c):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)
        with guard:
            active -= 1

    threads = [threading.Thread(target=store.run, args=(fn,), kwargs={"write": True}) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_active == 1


def test_guard_blocks_real_ankiweb(col):
    with pytest.raises(AssertionError, match="real sync server"):
        col.sync_collection(None, sync_media=False)


def test_write_creates_backup_read_does_not(make_store, tmp_path):
    store, _ = make_store()
    store.backup_dir = tmp_path / "backups"
    _, sync = store.run(lambda c: None, write=False)
    assert "backup_created" not in sync and not store.backup_dir.exists()
    _, sync = store.run(_add, write=True)
    assert sync["backup_created"] is True
    assert len(list(store.backup_dir.glob("*.colpkg"))) == 1
    # within the minimum interval no second backup is made
    _, sync = store.run(lambda c: None, write=True)
    assert "backup_created" not in sync
    assert len(list(store.backup_dir.glob("*.colpkg"))) == 1


def test_failed_backup_aborts_write(make_store, col_path, tmp_path):
    from anki_mcp.errors import BackupError

    store, syncer = make_store()
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    store.backup_dir = blocker
    with pytest.raises(BackupError, match="nothing was changed"):
        store.run(_add, write=True)
    assert _count(col_path) == 0 and syncer.calls == 1
