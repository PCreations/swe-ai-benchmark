class PipeSyntaxError(Exception):
    """Exit code 2: SYNTAX_ERROR."""


class InvalidPipe(Exception):
    """Exit code 3: INVALID_PIPE."""


class CacheError(Exception):
    """Exit code 5: CACHE_ERROR."""
