class PipeError(Exception):
    """Base error with a CLI exit code and stderr prefix."""

    code = 1
    prefix = "ERROR"


class SyntaxErr(PipeError):
    code = 2
    prefix = "SYNTAX_ERROR"


class InvalidPipe(PipeError):
    code = 3
    prefix = "INVALID_PIPE"


class CacheError(PipeError):
    code = 5
    prefix = "CACHE_ERROR"
