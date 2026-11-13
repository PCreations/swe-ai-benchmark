class PipeSyntaxError(Exception):
    """Bad TOML / .pipe syntax -> exit 2."""


class InvalidPipe(Exception):
    """Semantic pipeline error -> exit 3."""


class CacheError(Exception):
    """Cache configuration / storage error -> exit 5."""
