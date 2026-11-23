"""Error types with their associated exit codes."""


class CircError(Exception):
    type_name = "InternalError"
    exit_code = 4

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col

    def to_dict(self):
        return {
            "type": self.type_name,
            "message": self.message,
            "file": self.file,
            "line": self.line,
            "col": self.col,
        }


def _make(name, code):
    cls = type(name, (CircError,), {"type_name": name, "exit_code": code})
    return cls


CliUsageError = _make("CliUsageError", 1)
FileNotFoundErr = _make("FileNotFoundError", 1)
CircParseError = _make("CircParseError", 2)
DeclarationAfterAssignmentError = _make("DeclarationAfterAssignmentError", 3)
DuplicateNameError = _make("DuplicateNameError", 3)
UndefinedNameError = _make("UndefinedNameError", 3)
UnassignedSignalError = _make("UnassignedSignalError", 3)
InputAssignmentError = _make("InputAssignmentError", 3)
MultipleAssignmentError = _make("MultipleAssignmentError", 3)
ArityError = _make("ArityError", 3)
CycleError = _make("CycleError", 3)
InternalError = _make("InternalError", 4)
MissingInputError = _make("MissingInputError", 1)
UnknownInputError = _make("UnknownInputError", 1)
InputValueParseError = _make("InputValueParseError", 2)
WidthMismatchError = _make("WidthMismatchError", 3)
IndexOutOfBoundsError = _make("IndexOutOfBoundsError", 3)
InputWidthMismatchError = _make("InputWidthMismatchError", 3)
RadixNotAllowedIn3ValError = _make("RadixNotAllowedIn3ValError", 1)
UnknownInputFormatError = _make("UnknownInputFormatError", 1)
JsonParseError = _make("JsonParseError", 2)
JsonSchemaError = _make("JsonSchemaError", 3)
BenchParseError = _make("BenchParseError", 2)
RedefinitionError = _make("RedefinitionError", 3)
UnknownOutputFormatError = _make("UnknownOutputFormatError", 1)
UnsupportedFeatureError = _make("UnsupportedFeatureError", 1)
InputLimitExceeded = _make("InputLimitExceeded", 1)
PortMismatchError = _make("PortMismatchError", 3)
