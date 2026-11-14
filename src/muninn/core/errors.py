class InvalidIdentifierError(ValueError):
    pass


class ProjectExistsError(Exception):
    pass


class ProjectNotFoundError(Exception):
    pass


class RunNotFoundError(Exception):
    pass
