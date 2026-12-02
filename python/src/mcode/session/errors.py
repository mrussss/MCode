class SessionError(Exception):
    """会话异常的基类。"""


class SessionNotFoundError(SessionError):
    pass


class SessionBusyError(SessionError):
    pass


class SessionCorruptionError(SessionError):
    pass


class SessionSchemaVersionError(SessionError):
    pass


class EntryNotFoundError(SessionError):
    pass


class InvalidBranchOperationError(SessionError):
    pass


class DuplicateEntryError(SessionCorruptionError):
    pass


class SessionPersistenceError(SessionError):
    pass
