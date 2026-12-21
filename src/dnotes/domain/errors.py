"""Errors exposed by Dnotes services."""


class DnotesError(Exception):
    def __init__(self, code: str, message: str, recoverable: bool) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.recoverable = recoverable
