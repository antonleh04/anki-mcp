"""Command line interface: `anki-mcp <command>`.

  serve                  run the MCP server (default command of the Docker image)
  setup                  first-time setup: generate token, log in, download collection
  login                  log in to AnkiWeb / sync server; stores only the token (hkey)
  download               one-time full DOWNLOAD of the collection (never uploads)
  create-note-type       create a simple note type and sync it
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from anki.collection import Collection
from anki.sync import SyncOutput
from anki.sync_pb2 import SyncAuth

from . import notes
from .auth import MIN_TOKEN_LENGTH
from .config import Settings, load_settings
from .errors import AnkiMcpError, PostSyncError, SetupError, SyncAbortedError
from .server import build_store, serve
from .store import AnkiStore, SyncState, collection_lock, status_name, sync_ok

Downloader = Callable[[Collection, SyncAuth], None]
Out = Callable[[str], None]


# --- .env ------------------------------------------------------------------------


def set_env_var(env_file: Path, key: str, value: str) -> None:
    """Set/replace KEY=value in an env file, keeping all other lines.

    Writes in place (no rename) because the file is bind-mounted into the container.
    """
    if env_file.is_dir():
        raise SetupError(
            f"{env_file} is a directory (Docker creates one if the file did not exist). "
            "Remove it and create the file first: cp .env.example .env"
        )
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    new_line = f"{key}={value}"
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i] = new_line
            break
    else:
        lines.append(new_line)
    with open(env_file, "a+") as fh:
        fh.seek(0)
        fh.truncate()
        fh.write("\n".join(lines) + "\n")
    os.chmod(env_file, 0o600)


# --- login -----------------------------------------------------------------------


def sync_login(username: str, password: str, endpoint: str | None) -> SyncAuth:
    # Throwaway collection, only used to call the backend's login function
    with tempfile.TemporaryDirectory() as tmp:
        col = Collection(str(Path(tmp) / "login.anki2"))
        try:
            return col.sync_login(username, password, endpoint=endpoint)
        finally:
            col.close()


def login(
    settings: Settings,
    *,
    ask: Callable[[str], str] = input,
    ask_secret: Callable[[str], str] = getpass.getpass,
    out: Out = print,
) -> str:
    """Interactive login. Stores ONLY the hkey in the env file, never the password."""
    server = settings.sync_endpoint or "AnkiWeb"
    username = ask(f"{server} username / e-mail: ").strip()
    password = ask_secret("Password (will not be stored): ")
    if not username or not password:
        raise SetupError("Login cancelled.")
    try:
        auth = sync_login(username, password, settings.sync_endpoint)
    except Exception as e:
        raise SetupError(f"Login failed: {e}") from e
    set_env_var(settings.env_file, "ANKI_HKEY", auth.hkey)
    if auth.endpoint:
        SyncState(settings.sync_state_path).set_endpoint(auth.endpoint)
    out(f"Logged in. Sync token (hkey) saved to {settings.env_file.name}; the password was not stored.")
    return auth.hkey


# --- download --------------------------------------------------------------------


def real_full_download(col: Collection, auth: SyncAuth) -> None:
    col.close_for_full_sync()
    col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
    col.reopen(after_full_sync=True)


def _backup(path: Path) -> Path:
    backup_dir = path.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}{path.suffix}"
    shutil.move(str(path), target)
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        if side.exists():
            side.unlink()
    return target


def download(
    store: AnkiStore,
    *,
    redownload: bool = False,
    downloader: Downloader = real_full_download,
    out: Out = print,
) -> None:
    """Fetch the collection from the sync server. Only ever DOWNLOADS, and only into an
    empty local copy; with redownload=True an existing copy is moved to data/backups/ first."""
    path = store.collection_path
    with collection_lock(store.lock_path):
        if redownload and path.exists():
            out(f"Backed up old local copy to {_backup(path)}")
        fresh = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        col = Collection(str(path))
        try:
            result = store.sync_raw(col)
            out(f"Sync status: {status_name(result.required)}")
            if result.required == SyncOutput.FULL_UPLOAD:
                raise SyncAbortedError(
                    "The sync server asks for an UPLOAD (is the server-side collection empty?). "
                    "This tool never uploads. Sync once from the Anki desktop app first."
                )
            if result.required in (SyncOutput.FULL_SYNC, SyncOutput.FULL_DOWNLOAD):
                if not fresh or col.note_count() > 0:
                    raise SyncAbortedError(
                        "A full sync is required, but the local copy is not empty. Nothing was "
                        "changed. If the server's version is the right one, use --redownload."
                    )
                out("Downloading collection (full download) ...")
                downloader(col, store.auth())
            elif not sync_ok(result.required):
                raise SyncAbortedError(f"Unexpected sync status {status_name(result.required)}.")
            out(f"Local collection ready: {col.note_count()} notes.")
        finally:
            col.close()


# --- create-note-type ------------------------------------------------------------


def create_note_type(store: AnkiStore, name: str, fields: list[str], reverse: bool, out: Out = print) -> None:
    try:
        model, _ = store.run(lambda col: notes.create_note_type(col, name, fields, reverse)["name"], write=True)
    except PostSyncError as e:
        raise SyncAbortedError(
            f"{e}\nThe note type exists only locally now. Create it in the Anki desktop app instead, "
            "sync there, and run 'anki-mcp download --redownload'."
        ) from e
    out(f"Note type '{model}' created and synced.")


# --- setup -----------------------------------------------------------------------


def setup(settings: Settings, *, out: Out = print, login_fn=login, download_fn=download) -> None:
    if not settings.env_file.exists():
        set_env_var(settings.env_file, "MCP_BEARER_TOKEN", "")
    if len(settings.bearer_token) < MIN_TOKEN_LENGTH:
        token = secrets.token_urlsafe(32)
        set_env_var(settings.env_file, "MCP_BEARER_TOKEN", token)
        settings = replace(settings, bearer_token=token)
        out(f"Generated MCP_BEARER_TOKEN and saved it to {settings.env_file.name}.")
    else:
        out("MCP_BEARER_TOKEN already set.")

    if not settings.hkey:
        settings = replace(settings, hkey=login_fn(settings, out=out))
    else:
        out("Sync login already set (ANKI_HKEY). Use 'anki-mcp login' to log in again.")

    if not settings.collection_path.exists():
        download_fn(build_store(settings), out=out)
    else:
        out("Local collection already exists. Use 'anki-mcp download --redownload' to replace it.")

    out(
        "\nSetup complete. Next steps:\n"
        "  1. Start the server:   docker compose up -d\n"
        "  2. Add a custom connector in your MCP client, e.g. Claude:\n"
        f"       URL:     https://{settings.public_host or '<your-domain>'}/mcp\n"
        f"       Header:  Authorization: Bearer {settings.bearer_token}\n"
    )


# --- main ------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="anki-mcp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the MCP server")
    sub.add_parser("setup", help="first-time setup (token, login, download)")
    sub.add_parser("login", help="log in again (stores only the sync token)")
    p_dl = sub.add_parser("download", help="download the collection from the sync server")
    p_dl.add_argument("--redownload", action="store_true", help="back up the local copy and download again")
    p_nt = sub.add_parser("create-note-type", help="create a simple note type")
    p_nt.add_argument("name")
    p_nt.add_argument("--fields", required=True, help="comma-separated, e.g. 'Front,Back,Example'")
    p_nt.add_argument("--reverse", action="store_true", help="add a reverse card (field 2 -> field 1)")
    args = parser.parse_args(argv)

    settings = load_settings()
    try:
        if args.command == "serve":
            serve(settings)
        elif args.command == "setup":
            setup(settings)
        elif args.command == "login":
            login(settings)
        elif args.command == "download":
            download(build_store(settings), redownload=args.redownload)
        elif args.command == "create-note-type":
            create_note_type(build_store(settings), args.name, args.fields.split(","), args.reverse)
    except AnkiMcpError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
