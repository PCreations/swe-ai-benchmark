"""Error types mapped to process exit codes."""


class PipelineError(Exception):
    kind = "ERROR"
    exit_code = 1

    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg

    def render(self):
        return "%s:%s" % (self.kind, self.msg)


class PipeSyntaxError(PipelineError):
    kind = "SYNTAX_ERROR"
    exit_code = 2


class InvalidPipe(PipelineError):
    kind = "INVALID_PIPE"
    exit_code = 3


class CacheError(PipelineError):
    kind = "CACHE_ERROR"
    exit_code = 5
