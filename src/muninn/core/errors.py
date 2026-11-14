class InvalidIdentifierError(ValueError):
    pass


class ProjectExistsError(Exception):
    pass


class ProjectNotFoundError(Exception):
    pass


class RunNotFoundError(Exception):
    pass


class FlowLoadError(Exception):
    pass


class ModelUnavailableError(Exception):
    pass


class RunNotResumableError(Exception):
    pass
