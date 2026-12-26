"""Errors shown to the user. Each class has a distinct exit code for scripts."""


class LlmcError(Exception):
    exit_code = 1

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint
        self.status: int | None = None  # of the server's reply


class ConfigError(LlmcError):
    exit_code = 2


class TLSError(LlmcError):
    exit_code = 3


class ConnectError(LlmcError):
    exit_code = 4


class AuthError(LlmcError):
    exit_code = 5
