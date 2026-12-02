class ContextError(Exception):
    """Base class for context preparation failures."""


class ContextBudgetExceeded(ContextError):
    pass


class ContextEstimationError(ContextError):
    pass


class CompactionError(ContextError):
    pass


class CompactionValidationError(CompactionError):
    pass


class ContextHistoryError(ContextError):
    pass
