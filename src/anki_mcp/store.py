"""Collection access: locking, open/close, and a sync before and after every change.

Ground rule: there is NO full upload anywhere in the server. If the sync server asks
for a full sync (in either direction), the operation is aborted with an error message.
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

from anki.collection import Collection
from anki.sync import SyncOutput
from anki.sync_pb2 import SyncAuth

from .errors import BusyError, PostSyncError, SetupError, SyncAbortedError

log = logging.getLogger(__name__)

T = TypeVar("T")

# (Collection, SyncAuth) -> SyncOutput. Tests inject a fake.
Syncer = Callable[[Collection, SyncAuth], SyncOutput]

LOCK_TIMEOUT_SECS = 120.0

_thread_lock = threading.Lock()

_REQUIRED_NAMES = {
    SyncOutput.NO_CHANGES: "NO_CHANGES",
    SyncOutput.NORMAL_SYNC: "NORMAL_SYNC",
    SyncOutput.FULL_SYNC: "FULL_SYNC",
    SyncOutput.FULL_DOWNLOAD: "FULL_DOWNLOAD",
    SyncOutput.FULL_UPLOAD: "FULL_UPLOAD",
}
_OK = {SyncOutput.NO_CHANGES, SyncOutput.NORMAL_SYNC}

FULL_SYNC_HINT = (
    "The sync server requires a FULL sync (this server's copy and AnkiWeb have diverged). "
    "This server deliberately never does that automatically. To fix it: resolve the conflict "
    "in the Anki desktop app (sync there), then run 'anki-mcp download --redownload' on the server."
)


def status_name(required: int) -> str:
    return _REQUIRED_NAMES.get(required, str(required))


def sync_ok(required: int) -> bool:
    return required in _OK


def real_syncer(col: Collection, auth: SyncAuth) -> SyncOutput:
    return col.sync_collection(auth, sync_media=False)


@contextmanager
def collection_lock(lock_path: Path, timeout: float = LOCK_TIMEOUT_SECS) -> Iterator[None]:
    """Exclusive access: a thread lock (in-process) plus flock (across processes,
    e.g. against a CLI command running at the same time)."""
    if not _thread_lock.acquire(timeout=timeout):
        raise BusyError("The Anki collection is busy. Please try again in a moment.")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+") as fh:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EAGAIN, errno.EACCES):
                        raise
                    if time.monotonic() > deadline:
                        raise BusyError("The Anki collection is locked by another process.") from e
                    time.sleep(0.2)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        _thread_lock.release()


class SyncState:
    """Persists the sync endpoint (shard) that AnkiWeb may assign to us."""

    def __init__(self, path: Path):
        self.path = path

    def endpoint(self) -> str | None:
        try:
            return json.loads(self.path.read_text()).get("endpoint") or None
        except FileNotFoundError:
            return None

    def set_endpoint(self, endpoint: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"endpoint": endpoint}))


class AnkiStore:
    def __init__(
        self,
        collection_path: Path,
        lock_path: Path,
        sync_state: SyncState,
        hkey: str,
        syncer: Syncer = real_syncer,
        default_endpoint: str | None = None,
    ):
        self.collection_path = collection_path
        self.lock_path = lock_path
        self.sync_state = sync_state
        self.hkey = hkey
        self.syncer = syncer
        self.default_endpoint = default_endpoint

    def auth(self) -> SyncAuth:
        if not self.hkey:
            raise SetupError("No sync login configured (ANKI_HKEY is empty). Run 'anki-mcp setup' first.")
        auth = SyncAuth(hkey=self.hkey)
        endpoint = self.sync_state.endpoint() or self.default_endpoint
        if endpoint:
            auth.endpoint = endpoint
        return auth

    def sync_raw(self, col: Collection) -> SyncOutput:
        """Normal sync without judging the result (used by the download command)."""
        auth = self.auth()
        try:
            out = self.syncer(col, auth)
        except Exception as e:  # network, auth, server ...
            raise SyncAbortedError(f"Sync failed: {e}") from e
        if out.new_endpoint:
            self.sync_state.set_endpoint(out.new_endpoint)
        return out

    def sync(self, col: Collection) -> dict:
        """Normal sync. Raises SyncAbortedError on errors or if a full sync is required."""
        out = self.sync_raw(col)
        info = {"status": status_name(out.required)}
        if out.server_message:
            info["server_message"] = out.server_message
        if not sync_ok(out.required):
            raise SyncAbortedError(f"{FULL_SYNC_HINT} (status: {info['status']})")
        return info

    def run(self, fn: Callable[[Collection], T], *, write: bool) -> tuple[T, dict]:
        """Run fn under the lock: sync -> fn -> (if write) sync.

        If the first sync fails, fn is NOT executed.
        """
        with collection_lock(self.lock_path):
            if not self.collection_path.exists():
                raise SetupError("Local collection is missing. Run 'anki-mcp setup' first.")
            col = Collection(str(self.collection_path))
            try:
                sync_info: dict = {"before": self.sync(col)}
                result = fn(col)
                if write:
                    try:
                        sync_info["after"] = self.sync(col)
                    except SyncAbortedError as e:
                        raise PostSyncError(
                            "The change was saved LOCALLY on the server but NOT synced. "
                            f"Reason: {e} -- Local result: {json.dumps(result, ensure_ascii=False)}"
                        ) from e
                return result, sync_info
            finally:
                col.close()
