class HarnessError(RuntimeError):
    pass


class RunAlreadyActiveError(HarnessError):
    pass


class MessageCommitError(HarnessError):
    pass
