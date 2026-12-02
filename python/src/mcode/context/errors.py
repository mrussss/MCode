class ContextError(Exception):
    """上下文准备异常的基类。"""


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
