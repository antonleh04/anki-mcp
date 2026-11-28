"""Settings from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    env_file: Path
    bearer_token: str
    hkey: str
    sync_endpoint: str | None
    allowed_note_types: frozenset[str] | None
    public_host: str
    allow_token_in_path: bool
    host: str
    port: int

    @property
    def collection_path(self) -> Path:
        return self.data_dir / "collection.anki2"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / ".collection.lock"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def sync_state_path(self) -> Path:
        return self.data_dir / "sync_state.json"


def _list(value: str) -> frozenset[str] | None:
    items = frozenset(v.strip() for v in value.split(",") if v.strip())
    return items or None


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        data_dir=Path(env.get("ANKI_DATA_DIR", "data")).resolve(),
        env_file=Path(env.get("ANKI_ENV_FILE", ".env")).resolve(),
        bearer_token=env.get("MCP_BEARER_TOKEN", "").strip(),
        hkey=env.get("ANKI_HKEY", "").strip(),
        sync_endpoint=env.get("ANKI_SYNC_ENDPOINT", "").strip() or None,
        allowed_note_types=_list(env.get("ANKI_ALLOWED_NOTE_TYPES", "")),
        public_host=env.get("MCP_PUBLIC_HOST", "").strip(),
        allow_token_in_path=env.get("MCP_ALLOW_TOKEN_IN_PATH", "").strip().lower() in ("1", "true", "yes"),
        host=env.get("MCP_LISTEN_HOST", "0.0.0.0"),
        port=int(env.get("MCP_LISTEN_PORT", "8000")),
    )
