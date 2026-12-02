class SessionError(Exception):
    """Base class for Session failures."""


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
