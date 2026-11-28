from __future__ import annotations

import pytest
from anki.collection import Collection
from anki.sync import SyncOutput

from anki_mcp import notes
from anki_mcp.store import AnkiStore, SyncState

NOTE_TYPE = "Vocab"
FIELDS = ["Word", "Meaning", "Example"]


@pytest.fixture(autouse=True)
def no_real_sync_server(monkeypatch):
    """Any attempt to reach a real sync server (AnkiWeb) fails the test immediately."""

    def forbidden(*_a, **_kw):
        raise AssertionError("Test tried to contact a real sync server!")

    for name in ("sync_collection", "full_upload_or_download", "sync_login", "sync_media", "sync_status"):
        monkeypatch.setattr(Collection, name, forbidden)


class FakeSyncer:
    """Replaces the real sync. `results` are consumed in order; each entry is either
    a SyncOutput.required value or an exception to raise."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0
        self.new_endpoint = ""
        self.last_auth = None

    def __call__(self, col, auth):
        self.calls += 1
        self.last_auth = auth
        assert auth.hkey == "test-hkey"
        res = self.results.pop(0) if self.results else SyncOutput.NO_CHANGES
        if isinstance(res, Exception):
            raise res
        return SyncOutput(required=res, new_endpoint=self.new_endpoint)


@pytest.fixture
def col_path(tmp_path):
    path = tmp_path / "data" / "collection.anki2"
    path.parent.mkdir()
    col = Collection(str(path))
    notes.create_note_type(col, NOTE_TYPE, FIELDS, reverse=True)
    col.close()
    return path


@pytest.fixture
def col(col_path):
    c = Collection(str(col_path))
    yield c
    c.close()


@pytest.fixture
def make_store(col_path):
    def _make(*results, hkey="test-hkey"):
        syncer = FakeSyncer(*results)
        store = AnkiStore(
            collection_path=col_path,
            lock_path=col_path.parent / ".lock",
            sync_state=SyncState(col_path.parent / "sync_state.json"),
            hkey=hkey,
            syncer=syncer,
        )
        return store, syncer

    return _make


def N(word, meaning="", example="", tags=()):
    fields = {"Word": word, "Meaning": meaning}
    if example:
        fields["Example"] = example
    return notes.NoteInput(fields=fields, tags=list(tags))
