"""Public errors never contain database passwords or raw SQL."""


class QueryError(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


class SourceError(Exception):
    pass
