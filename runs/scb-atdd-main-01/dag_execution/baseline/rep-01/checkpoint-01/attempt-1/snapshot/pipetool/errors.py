class PipeSyntaxError(Exception):
    """Bad TOML / .pipe syntax -> exit 2."""


class InvalidPipe(Exception):
    """Semantic pipeline error -> exit 3."""
