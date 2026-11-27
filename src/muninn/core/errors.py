from datetime import datetime


class InvalidIdentifierError(ValueError):
    pass


class ProjectExistsError(Exception):
    pass


class ProjectNotFoundError(Exception):
    pass


class RunNotFoundError(Exception):
    pass


class ProjectChangedError(Exception):
    pass


class FlowLoadError(Exception):
    pass


class SkillNotFoundError(Exception):
    pass


class ModelUnavailableError(Exception):
    pass


class RunNotResumableError(Exception):
    pass


class RunInProgressError(RunNotResumableError):
    pass


class RunIdTakenError(RunNotResumableError):
    pass


class UsageLimitError(Exception):
    def __init__(self, message: str, resets_at: datetime | None = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


class BudgetReachedError(Exception):
    pass


class SpendCapReachedError(BudgetReachedError):
    pass


class SpendBookError(Exception):
    pass


class ModelCallError(Exception):
    pass


class LoginError(Exception):
    pass


class ToolUnavailableError(Exception):
    pass


class ToolFailedError(Exception):
    pass
