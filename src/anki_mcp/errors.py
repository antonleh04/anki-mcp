"""Error types. Their messages are returned verbatim to the MCP client."""


class AnkiMcpError(Exception):
    pass


class ValidationError(AnkiMcpError):
    pass


class NotFoundError(AnkiMcpError):
    pass


class SetupError(AnkiMcpError):
    pass


class BusyError(AnkiMcpError):
    pass


class SyncAbortedError(AnkiMcpError):
    """Sync before the change failed -> nothing was changed."""


class PostSyncError(AnkiMcpError):
    """The change was saved locally, but the sync afterwards failed."""


class BackupError(AnkiMcpError):
    """Backup before a change failed -> nothing was changed."""
