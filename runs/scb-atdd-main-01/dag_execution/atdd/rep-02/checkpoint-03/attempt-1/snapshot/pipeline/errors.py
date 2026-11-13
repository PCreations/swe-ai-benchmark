"""Error types for the pipeline runner."""


class PipeSyntaxError(Exception):
    """Bad .pipe or TOML syntax (exit 2)."""


class InvalidPipe(Exception):
    """Semantically invalid pipeline (exit 3)."""


class CacheError(Exception):
    """Cache failure (exit 5)."""
