class PipeError(Exception):
    kind = "INVALID_PIPE"
    code = 3

    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


class SyntaxErr(PipeError):
    kind = "SYNTAX_ERROR"
    code = 2


class InvalidPipe(PipeError):
    kind = "INVALID_PIPE"
    code = 3


class CacheError(PipeError):
    kind = "CACHE_ERROR"
    code = 5
