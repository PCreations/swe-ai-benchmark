"""AST node selection for `kind: "selector"` rules.

Sources are parsed with tree-sitter; each generic selector name maps to a
predicate over the language-specific tree-sitter nodes.
"""

import tree_sitter_cpp
import tree_sitter_go
import tree_sitter_haskell
import tree_sitter_java
import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_rust
from tree_sitter import Language, Parser

SELECTORS = (
    "program", "module", "namespace", "import", "export", "declaration",
    "definition", "variable_declaration", "constant_declaration",
    "type_declaration", "function_declaration", "method_declaration",
    "class_declaration", "interface_declaration", "struct_declaration",
    "enum_declaration", "field_declaration", "type", "generic_type",
    "parameter", "argument", "block", "statement", "return_statement",
    "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause",
    "for_statement", "while_statement", "do_while_statement", "try_statement",
    "catch_clause", "finally_clause", "expression", "assignment_expression",
    "call_expression", "member_expression", "subscript_expression",
    "binary_expression", "unary_expression", "conditional_expression",
    "literal", "string_literal", "numeric_literal", "boolean_literal",
    "null_literal", "array_literal", "object_literal", "annotation",
    "decorator", "attribute", "access_modifier", "operator", "identifier",
    "comment",
)

_LANG_MODULES = {
    "python": tree_sitter_python,
    "javascript": tree_sitter_javascript,
    "cpp": tree_sitter_cpp,
}
_NEW_LANG_MODULES = {
    "rust": tree_sitter_rust,
    "java": tree_sitter_java,
    "go": tree_sitter_go,
    "haskell": tree_sitter_haskell,
}
_PARSERS = {}


def _parser(lang):
    p = _PARSERS.get(lang)
    if p is None:
        mod = _LANG_MODULES.get(lang) or _NEW_LANG_MODULES[lang]
        p = Parser(Language(mod.language()))
        _PARSERS[lang] = p
    return p


# --------------------------------------------------------------------------
# Simple type-name tables: selector -> language -> set of node types
# --------------------------------------------------------------------------

_T = {
    "program": {"python": {"module"}, "javascript": {"program"},
                "cpp": {"translation_unit"}},
    "namespace": {"cpp": {"namespace_definition"}},
    "import": {"python": {"import_statement", "import_from_statement",
                          "future_import_statement"},
               "javascript": {"import_statement"},
               "cpp": {"preproc_include"}},
    "export": {"javascript": {"export_statement"}},
    "type": {"python": {"type"},
             "cpp": {"primitive_type", "type_identifier",
                     "sized_type_specifier", "template_type",
                     "placeholder_type_specifier", "type_descriptor"}},
    "generic_type": {"python": {"generic_type"}, "cpp": {"template_type"}},
    "block": {"python": {"block"}, "javascript": {"statement_block"},
              "cpp": {"compound_statement"}},
    "return_statement": {"python": {"return_statement"},
                         "javascript": {"return_statement"},
                         "cpp": {"return_statement", "co_return_statement"}},
    "throw_statement": {"python": {"raise_statement"},
                        "javascript": {"throw_statement"},
                        "cpp": {"throw_statement"}},
    "break_statement": {l: {"break_statement"} for l in _LANG_MODULES},
    "continue_statement": {l: {"continue_statement"} for l in _LANG_MODULES},
    "if_statement": {l: {"if_statement"} for l in _LANG_MODULES},
    "else_clause": {l: {"else_clause"} for l in _LANG_MODULES},
    "switch_statement": {"python": {"match_statement"},
                         "javascript": {"switch_statement"},
                         "cpp": {"switch_statement"}},
    "case_clause": {"python": {"case_clause"},
                    "javascript": {"switch_case", "switch_default"},
                    "cpp": {"case_statement"}},
    "for_statement": {"python": {"for_statement"},
                      "javascript": {"for_statement", "for_in_statement"},
                      "cpp": {"for_statement", "for_range_loop"}},
    "while_statement": {l: {"while_statement"} for l in _LANG_MODULES},
    "do_while_statement": {"javascript": {"do_statement"},
                           "cpp": {"do_statement"}},
    "try_statement": {"python": {"try_statement"},
                      "javascript": {"try_statement"},
                      "cpp": {"try_statement", "seh_try_statement"}},
    "catch_clause": {"python": {"except_clause", "except_group_clause"},
                     "javascript": {"catch_clause"},
                     "cpp": {"catch_clause", "seh_except_clause"}},
    "finally_clause": {"python": {"finally_clause"},
                       "javascript": {"finally_clause"},
                       "cpp": {"seh_finally_clause"}},
    "assignment_expression": {
        "python": {"assignment", "augmented_assignment", "named_expression"},
        "javascript": {"assignment_expression",
                       "augmented_assignment_expression"},
        "cpp": {"assignment_expression"}},
    "call_expression": {"python": {"call"}, "javascript": {"call_expression"},
                        "cpp": {"call_expression"}},
    "member_expression": {"python": {"attribute"},
                          "javascript": {"member_expression"},
                          "cpp": {"field_expression"}},
    "subscript_expression": {"python": {"subscript"},
                             "javascript": {"subscript_expression"},
                             "cpp": {"subscript_expression"}},
    "binary_expression": {
        "python": {"binary_operator", "boolean_operator",
                   "comparison_operator"},
        "javascript": {"binary_expression"},
        "cpp": {"binary_expression"}},
    "unary_expression": {
        "python": {"unary_operator", "not_operator"},
        "javascript": {"unary_expression", "update_expression"},
        "cpp": {"unary_expression", "update_expression",
                "pointer_expression"}},
    "conditional_expression": {"python": {"conditional_expression"},
                               "javascript": {"ternary_expression"},
                               "cpp": {"conditional_expression"}},
    "string_literal": {"python": {"string", "concatenated_string"},
                       "javascript": {"string", "template_string"},
                       "cpp": {"string_literal", "raw_string_literal",
                               "concatenated_string"}},
    "numeric_literal": {"python": {"integer", "float"},
                        "javascript": {"number"},
                        "cpp": {"number_literal"}},
    "boolean_literal": {l: {"true", "false"} for l in _LANG_MODULES},
    "null_literal": {"python": {"none"}, "javascript": {"null"},
                     "cpp": {"null"}},
    "array_literal": {"python": {"list", "tuple"}, "javascript": {"array"},
                      "cpp": {"initializer_list"}},
    "object_literal": {"python": {"dictionary"}, "javascript": {"object"}},
    "annotation": {"python": {"type"}},
    "decorator": {"python": {"decorator"}, "javascript": {"decorator"}},
    "attribute": {"cpp": {"attribute_declaration"}},
    "access_modifier": {"cpp": {"access_specifier"}},
    "identifier": {
        "python": {"identifier"},
        "javascript": {"identifier", "property_identifier",
                       "shorthand_property_identifier",
                       "private_property_identifier"},
        "cpp": {"identifier", "field_identifier", "type_identifier",
                "namespace_identifier"}},
    "comment": {"python": {"comment"},
                "javascript": {"comment", "html_comment"},
                "cpp": {"comment"}},
}
_T["module"] = _T["program"]

_EXPRESSIONS = {
    "python": {"call", "attribute", "subscript", "binary_operator",
               "boolean_operator", "comparison_operator", "unary_operator",
               "not_operator", "conditional_expression", "lambda", "await",
               "parenthesized_expression", "named_expression", "list",
               "dictionary", "set", "tuple", "list_comprehension",
               "dictionary_comprehension", "set_comprehension",
               "generator_expression", "string", "concatenated_string",
               "integer", "float", "true", "false", "none", "yield",
               "assignment", "augmented_assignment"},
    "javascript": {"call_expression", "member_expression",
                   "subscript_expression", "binary_expression",
                   "unary_expression", "update_expression",
                   "ternary_expression", "assignment_expression",
                   "augmented_assignment_expression", "arrow_function",
                   "function_expression", "generator_function", "class",
                   "new_expression", "await_expression", "yield_expression",
                   "parenthesized_expression", "sequence_expression",
                   "array", "object", "string", "template_string", "number",
                   "regex", "true", "false", "null", "this", "super"},
    "cpp": {"call_expression", "field_expression", "subscript_expression",
            "binary_expression", "unary_expression", "update_expression",
            "pointer_expression", "conditional_expression",
            "assignment_expression", "cast_expression", "sizeof_expression",
            "alignof_expression", "new_expression", "delete_expression",
            "lambda_expression", "parenthesized_expression",
            "comma_expression", "compound_literal_expression",
            "co_await_expression", "fold_expression", "string_literal",
            "raw_string_literal", "concatenated_string", "char_literal",
            "number_literal", "true", "false", "null", "this",
            "user_defined_literal"},
}

_LITERAL_KEYS = ("string_literal", "numeric_literal", "boolean_literal",
                 "null_literal", "array_literal", "object_literal")

_OP_CHARS = set("+-*/%=<>!&|^~?@:")
_PY_WORD_OPS = {"and", "or", "not", "in", "is"}
_PY_WORD_OP_PARENTS = {"boolean_operator", "not_operator",
                       "comparison_operator"}

_STATEMENT_EXTRA = {
    "python": {"function_definition", "class_definition",
               "decorated_definition"},
    "javascript": {"variable_declaration", "lexical_declaration",
                   "function_declaration", "generator_function_declaration",
                   "class_declaration"},
    "cpp": {"declaration"},
}


def _in(types, node, lang):
    return node.type in types.get(lang, ())


# --------------------------------------------------------------------------
# Predicates needing context
# --------------------------------------------------------------------------

def _py_in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        parent = parent.parent
    return (parent is not None and parent.type == "block"
            and parent.parent is not None
            and parent.parent.type == "class_definition")


def _cpp_in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "template_declaration":
        parent = parent.parent
    return parent is not None and parent.type == "field_declaration_list"


def _cpp_has_function_declarator(node):
    decl = node.child_by_field_name("declarator")
    while decl is not None:
        if decl.type == "function_declarator":
            return True
        if decl.type in ("pointer_declarator", "reference_declarator",
                         "attributed_declarator", "parenthesized_declarator"):
            nxt = decl.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in decl.named_children
                            if c.type.endswith("declarator")), None)
            decl = nxt
            continue
        return False
    return False


def _has_body(node):
    return node.child_by_field_name("body") is not None


def _py_assign_stmt(node):
    """Python assignment that is a statement (`x = 1`)."""
    return (node.type == "assignment" and node.parent is not None
            and node.parent.type == "expression_statement")


def _is_variable_declaration(node, lang):
    if lang == "python":
        return _py_assign_stmt(node) and not _py_in_class_body(node.parent)
    if lang == "javascript":
        return node.type in ("variable_declaration", "lexical_declaration")
    return (node.type == "declaration"
            and not _cpp_has_function_declarator(node))


def _is_constant_declaration(node, lang):
    if not _is_variable_declaration(node, lang):
        return False
    if lang == "python":
        left = node.child_by_field_name("left")
        return (left is not None and left.type == "identifier"
                and left.text.decode("utf-8", "replace").isupper())
    if lang == "javascript":
        return (node.type == "lexical_declaration" and node.child_count
                and node.children[0].type == "const")
    return any(c.type == "type_qualifier"
               and c.text in (b"const", b"constexpr", b"constinit")
               for c in node.children)


def _is_function_declaration(node, lang):
    if lang == "python":
        return node.type == "function_definition" and not _py_in_class_body(node)
    if lang == "javascript":
        return node.type in ("function_declaration",
                             "generator_function_declaration")
    if node.type == "function_definition":
        return not _cpp_in_class_body(node)
    if node.type == "declaration":
        return _cpp_has_function_declarator(node)
    return False


def _is_method_declaration(node, lang):
    if lang == "python":
        return node.type == "function_definition" and _py_in_class_body(node)
    if lang == "javascript":
        return node.type == "method_definition"
    if node.type == "function_definition":
        return _cpp_in_class_body(node)
    if node.type == "field_declaration":
        return _cpp_has_function_declarator(node)
    return False


def _is_class_declaration(node, lang):
    if lang == "python":
        return node.type == "class_definition"
    if lang == "javascript":
        return node.type in ("class_declaration", "class")
    return node.type == "class_specifier" and _has_body(node)


def _is_struct_declaration(node, lang):
    return (lang == "cpp" and node.type in ("struct_specifier",
                                            "union_specifier")
            and _has_body(node))


def _is_enum_declaration(node, lang):
    return lang == "cpp" and node.type == "enum_specifier" and _has_body(node)


def _is_field_declaration(node, lang):
    if lang == "python":
        return _py_assign_stmt(node) and _py_in_class_body(node.parent)
    if lang == "javascript":
        return node.type == "field_definition"
    return (node.type == "field_declaration"
            and not _cpp_has_function_declarator(node))


def _is_type_declaration(node, lang):
    if lang == "python":
        return node.type == "type_alias_statement"
    if lang == "cpp":
        return node.type in ("type_definition", "alias_declaration")
    return False


def _is_definition(node, lang):
    return (_is_function_declaration(node, lang) and node.type != "declaration"
            or _is_method_declaration(node, lang)
            and node.type != "field_declaration"
            or _is_class_declaration(node, lang)
            or _is_struct_declaration(node, lang)
            or _is_enum_declaration(node, lang)
            or (lang == "cpp" and node.type in ("namespace_definition",
                                                "concept_definition")))


def _is_declaration(node, lang):
    return (_is_variable_declaration(node, lang)
            or _is_function_declaration(node, lang)
            or _is_method_declaration(node, lang)
            or _is_class_declaration(node, lang)
            or _is_struct_declaration(node, lang)
            or _is_enum_declaration(node, lang)
            or _is_field_declaration(node, lang)
            or _is_type_declaration(node, lang)
            or (lang == "cpp" and node.type in ("namespace_definition",
                                                "using_declaration",
                                                "static_assert_declaration",
                                                "template_declaration")))


def _is_parameter(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or node.type == "comment":
        return False
    if lang == "python":
        return parent.type in ("parameters", "lambda_parameters") \
            and node.type not in ("positional_separator", "keyword_separator")
    if lang == "javascript":
        return parent.type == "formal_parameters"
    return parent.type == "parameter_list"


def _is_argument(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or node.type == "comment":
        return False
    if lang == "python":
        return parent.type == "argument_list"
    if lang == "javascript":
        return parent.type == "arguments"
    return parent.type == "argument_list"


def _is_statement(node, lang):
    t = node.type
    if t.endswith("_statement"):
        return not (lang == "cpp" and t == "case_statement")
    if lang == "cpp" and t in ("for_range_loop", "compound_statement"):
        return True
    return t in _STATEMENT_EXTRA.get(lang, ())


def _is_expression(node, lang):
    return node.type in _EXPRESSIONS[lang]


def _is_literal(node, lang):
    if lang == "cpp" and node.type == "char_literal":
        return True
    return any(_in(_T[k], node, lang) for k in _LITERAL_KEYS)


def _is_operator(node, lang):
    if node.is_named or node.child_count:
        return False
    parent = node.parent
    if parent is None:
        return False
    t = node.type
    if lang == "python" and t in _PY_WORD_OPS:
        return parent.type in _PY_WORD_OP_PARENTS
    if not t or not all(c in _OP_CHARS for c in t):
        return False
    # ':' alone is punctuation (slices, labels, dict pairs ...)
    if t in (":", "::"):
        return False
    return True


_PREDICATES = {
    "variable_declaration": _is_variable_declaration,
    "constant_declaration": _is_constant_declaration,
    "function_declaration": _is_function_declaration,
    "method_declaration": _is_method_declaration,
    "class_declaration": _is_class_declaration,
    "struct_declaration": _is_struct_declaration,
    "enum_declaration": _is_enum_declaration,
    "interface_declaration": lambda node, lang: False,
    "field_declaration": _is_field_declaration,
    "type_declaration": _is_type_declaration,
    "definition": _is_definition,
    "declaration": _is_declaration,
    "parameter": _is_parameter,
    "argument": _is_argument,
    "statement": _is_statement,
    "expression": _is_expression,
    "literal": _is_literal,
    "operator": _is_operator,
}


# --------------------------------------------------------------------------
# Rust, Java, Go and Haskell
# --------------------------------------------------------------------------

NEW_LANGS = ("rust", "java", "go", "haskell")

_RUST_TYPES = {"primitive_type", "type_identifier", "generic_type",
               "reference_type", "scoped_type_identifier", "array_type",
               "tuple_type", "pointer_type", "function_type", "unit_type",
               "dynamic_type", "abstract_type", "never_type"}
_JAVA_TYPES = {"integral_type", "floating_point_type", "boolean_type",
               "void_type", "type_identifier", "generic_type", "array_type",
               "scoped_type_identifier"}
_GO_TYPES = {"type_identifier", "qualified_type", "pointer_type",
             "slice_type", "array_type", "map_type", "generic_type",
             "struct_type", "interface_type", "function_type", "channel_type"}

_NT = {
    "program": {"rust": {"source_file"}, "java": {"program"},
                "go": {"source_file"}, "haskell": {"haskell"}},
    "namespace": {"rust": {"mod_item"}, "java": {"package_declaration"},
                  "go": {"package_clause"}},
    "import": {"rust": {"use_declaration", "extern_crate_declaration"},
               "java": {"import_declaration"}, "go": {"import_declaration"},
               "haskell": {"import"}},
    "export": {"haskell": {"export"}},
    "variable_declaration": {"rust": {"let_declaration", "static_item"},
                             "java": {"local_variable_declaration"},
                             "go": {"var_declaration", "short_var_declaration"},
                             "haskell": {"bind"}},
    "constant_declaration": {"rust": {"const_item"},
                             "go": {"const_declaration"}},
    "type_declaration": {"rust": {"type_item"}, "go": {"type_declaration"},
                         "haskell": {"type_synomym", "data_type", "newtype",
                                     "type_family"}},
    "class_declaration": {"java": {"class_declaration", "record_declaration"},
                          "haskell": {"class"}},
    "interface_declaration": {"rust": {"trait_item"},
                              "java": {"interface_declaration",
                                       "annotation_type_declaration"}},
    "struct_declaration": {"rust": {"struct_item", "union_item"}},
    "enum_declaration": {"rust": {"enum_item"}, "java": {"enum_declaration"}},
    "field_declaration": {"rust": {"field_declaration"},
                          "java": {"field_declaration", "constant_declaration"},
                          "go": {"field_declaration"}, "haskell": {"field"}},
    "type": {"rust": _RUST_TYPES, "java": _JAVA_TYPES, "go": _GO_TYPES,
             "haskell": {"name"}},
    "generic_type": {"rust": {"generic_type"}, "java": {"generic_type"},
                     "go": {"generic_type"}},
    "block": {"rust": {"block"}, "java": {"block"}, "go": {"block"}},
    "return_statement": {"rust": {"return_expression"},
                         "java": {"return_statement"},
                         "go": {"return_statement"}},
    "throw_statement": {"java": {"throw_statement"}},
    "break_statement": {"rust": {"break_expression"},
                        "java": {"break_statement"}, "go": {"break_statement"}},
    "continue_statement": {"rust": {"continue_expression"},
                           "java": {"continue_statement"},
                           "go": {"continue_statement"}},
    "if_statement": {"rust": {"if_expression"}, "java": {"if_statement"},
                     "go": {"if_statement"}, "haskell": {"conditional"}},
    "else_clause": {"rust": {"else_clause"}},
    "switch_statement": {"rust": {"match_expression"},
                         "java": {"switch_expression"},
                         "go": {"expression_switch_statement",
                                "type_switch_statement", "select_statement"},
                         "haskell": {"case"}},
    "case_clause": {"rust": {"match_arm"},
                    "java": {"switch_block_statement_group", "switch_rule"},
                    "go": {"expression_case", "default_case", "type_case",
                           "communication_case"},
                    "haskell": {"alternative"}},
    "for_statement": {"rust": {"for_expression"},
                      "java": {"for_statement", "enhanced_for_statement"},
                      "go": {"for_statement"}},
    "while_statement": {"rust": {"while_expression"},
                        "java": {"while_statement"}},
    "do_while_statement": {"java": {"do_statement"}},
    "try_statement": {"java": {"try_statement", "try_with_resources_statement"}},
    "catch_clause": {"java": {"catch_clause"}},
    "finally_clause": {"java": {"finally_clause"}},
    "assignment_expression": {"rust": {"assignment_expression",
                                       "compound_assignment_expr"},
                              "java": {"assignment_expression"},
                              "go": {"assignment_statement"}},
    "call_expression": {"rust": {"call_expression"},
                        "java": {"method_invocation"},
                        "go": {"call_expression"}, "haskell": {"apply"}},
    "member_expression": {"rust": {"field_expression"},
                          "java": {"field_access"},
                          "go": {"selector_expression"}},
    "subscript_expression": {"rust": {"index_expression"},
                             "java": {"array_access"},
                             "go": {"index_expression"}},
    "binary_expression": {"rust": {"binary_expression"},
                          "java": {"binary_expression"},
                          "go": {"binary_expression"}, "haskell": {"infix"}},
    "unary_expression": {"rust": {"unary_expression", "reference_expression"},
                         "java": {"unary_expression", "update_expression"},
                         "go": {"unary_expression"},
                         "haskell": {"negation"}},
    "conditional_expression": {"java": {"ternary_expression"},
                               "haskell": {"conditional"}},
    "string_literal": {"rust": {"string_literal", "raw_string_literal"},
                       "java": {"string_literal"},
                       "go": {"interpreted_string_literal",
                              "raw_string_literal"},
                       "haskell": {"string"}},
    "numeric_literal": {"rust": {"integer_literal", "float_literal"},
                        "java": {"decimal_integer_literal",
                                 "hex_integer_literal", "octal_integer_literal",
                                 "binary_integer_literal",
                                 "decimal_floating_point_literal",
                                 "hex_floating_point_literal"},
                        "go": {"int_literal", "float_literal",
                               "imaginary_literal"},
                        "haskell": {"integer", "float"}},
    "boolean_literal": {"rust": {"boolean_literal"}, "java": {"true", "false"},
                        "go": {"true", "false"}},
    "null_literal": {"java": {"null_literal"}, "go": {"nil"}},
    "array_literal": {"rust": {"array_expression"},
                      "java": {"array_initializer"}, "haskell": {"list"}},
    "object_literal": {"rust": {"struct_expression"}},
    "annotation": {"java": {"annotation", "marker_annotation"}},
    "attribute": {"rust": {"attribute_item", "inner_attribute_item"}},
    "access_modifier": {"rust": {"visibility_modifier"}},
    "identifier": {"rust": {"identifier", "field_identifier", "type_identifier",
                            "shorthand_field_identifier"},
                   "java": {"identifier", "type_identifier"},
                   "go": {"identifier", "field_identifier", "type_identifier",
                          "package_identifier"},
                   "haskell": {"variable", "constructor"}},
    "comment": {"rust": {"line_comment", "block_comment"},
                "java": {"line_comment", "block_comment"},
                "go": {"comment"}, "haskell": {"comment", "haddock"}},
}
_NT["module"] = _NT["program"]

_N_EXPRESSIONS = {
    "rust": {"call_expression", "macro_invocation", "field_expression",
             "index_expression", "binary_expression", "unary_expression",
             "reference_expression", "assignment_expression",
             "compound_assignment_expr", "if_expression", "match_expression",
             "closure_expression", "block", "try_expression", "await_expression",
             "range_expression", "type_cast_expression", "tuple_expression",
             "array_expression", "struct_expression", "parenthesized_expression",
             "return_expression", "break_expression", "continue_expression",
             "loop_expression", "while_expression", "for_expression",
             "string_literal", "raw_string_literal", "char_literal",
             "integer_literal", "float_literal", "boolean_literal",
             "unit_expression"},
    "java": {"method_invocation", "field_access", "array_access",
             "binary_expression", "unary_expression", "update_expression",
             "ternary_expression", "assignment_expression",
             "object_creation_expression", "array_creation_expression",
             "lambda_expression", "method_reference", "cast_expression",
             "instanceof_expression", "parenthesized_expression",
             "switch_expression", "string_literal", "character_literal",
             "decimal_integer_literal", "hex_integer_literal",
             "octal_integer_literal", "binary_integer_literal",
             "decimal_floating_point_literal", "hex_floating_point_literal",
             "true", "false", "null_literal", "this", "class_literal"},
    "go": {"call_expression", "selector_expression", "index_expression",
           "slice_expression", "binary_expression", "unary_expression",
           "type_assertion_expression", "type_conversion_expression",
           "parenthesized_expression", "composite_literal", "func_literal",
           "interpreted_string_literal", "raw_string_literal", "int_literal",
           "float_literal", "imaginary_literal", "rune_literal", "true",
           "false", "nil", "iota"},
    "haskell": {"apply", "infix", "negation", "conditional", "case", "let_in",
                "do", "lambda", "list", "tuple", "unit", "literal",
                "left_section", "right_section", "parens", "list_comprehension",
                "arithmetic_sequence", "record", "projection"},
}

_N_DEF_EXTRA = {
    "rust": {"struct_item", "enum_item", "union_item", "trait_item",
             "impl_item", "mod_item"},
    "java": {"class_declaration", "record_declaration", "interface_declaration",
             "enum_declaration", "annotation_type_declaration"},
    "go": {"type_declaration"},
    "haskell": {"data_type", "newtype", "class", "instance"},
}
_N_DECL_EXTRA = {
    "rust": {"let_declaration", "static_item", "const_item", "type_item",
             "field_declaration", "use_declaration", "function_signature_item"},
    "java": {"local_variable_declaration", "field_declaration",
             "constant_declaration"},
    "go": {"var_declaration", "const_declaration", "short_var_declaration",
           "field_declaration"},
    "haskell": {"signature", "type_synomym", "type_family", "field"},
}


def _rust_in_impl_or_trait(node):
    parent = node.parent
    return (parent is not None and parent.type == "declaration_list"
            and parent.parent is not None
            and parent.parent.type in ("impl_item", "trait_item"))


def _hs_in_class_or_instance(node):
    parent = node.parent
    return parent is not None and parent.type in ("class_declarations",
                                                  "instance_declarations")


def _n_function(node, lang):
    t = node.type
    if lang == "rust":
        return (t in ("function_item", "function_signature_item")
                and not _rust_in_impl_or_trait(node))
    if lang == "go":
        return t == "function_declaration"
    if lang == "haskell":
        return t == "function" and not _hs_in_class_or_instance(node) \
            and node.parent is not None and node.parent.type in (
                "declarations", "local_binds", "where")
    return False


def _n_method(node, lang):
    t = node.type
    if lang == "rust":
        return (t in ("function_item", "function_signature_item")
                and _rust_in_impl_or_trait(node))
    if lang == "java":
        return t in ("method_declaration", "constructor_declaration",
                     "compact_constructor_declaration")
    if lang == "go":
        return t in ("method_declaration", "method_elem", "method_spec")
    if lang == "haskell":
        return (t in ("function", "bind", "signature")
                and _hs_in_class_or_instance(node))
    return False


def _go_type_spec_kind(node):
    if node.type != "type_spec":
        return None
    typ = node.child_by_field_name("type")
    return typ.type if typ is not None else None


def _n_interface(node, lang):
    if lang == "go":
        return _go_type_spec_kind(node) == "interface_type"
    return node.type in _NT["interface_declaration"].get(lang, ())


def _n_struct(node, lang):
    if lang == "go":
        return _go_type_spec_kind(node) == "struct_type"
    return node.type in _NT["struct_declaration"].get(lang, ())


def _java_has_modifier(node, words):
    for c in node.children:
        if c.type == "modifiers":
            return any(m.type in words for m in c.children)
    return False


def _n_variable(node, lang):
    if lang == "haskell":
        return (node.type == "bind" and not _hs_in_class_or_instance(node))
    return node.type in _NT["variable_declaration"].get(lang, ())


def _n_constant(node, lang):
    if lang == "java":
        return (node.type in ("local_variable_declaration", "field_declaration")
                and _java_has_modifier(node, ("final",))
                or node.type == "constant_declaration")
    return node.type in _NT["constant_declaration"].get(lang, ())


def _n_definition(node, lang):
    return (_n_function(node, lang) and node.type != "function_signature_item"
            or _n_method(node, lang) and node.type not in (
                "function_signature_item", "signature", "method_elem",
                "method_spec")
            and not (lang == "java" and node.child_by_field_name("body") is None)
            or node.type in _N_DEF_EXTRA[lang])


def _n_declaration(node, lang):
    return (_n_function(node, lang) or _n_method(node, lang)
            or _n_variable(node, lang) or _n_constant(node, lang)
            or node.type in _N_DEF_EXTRA[lang]
            or node.type in _N_DECL_EXTRA[lang])


def _n_parameter(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or "comment" in node.type:
        return False
    if lang == "rust":
        return parent.type in ("parameters", "closure_parameters") \
            and node.type != "attribute_item"
    if lang == "java":
        return parent.type in ("formal_parameters", "inferred_parameters") \
            and node.type != "receiver_parameter"
    if lang == "go":
        return parent.type == "parameter_list"
    return parent.type == "patterns"


def _n_argument(node, lang):
    parent = node.parent
    if parent is None or not node.is_named or "comment" in node.type:
        return False
    if lang == "rust":
        return parent.type == "arguments"
    if lang in ("java", "go"):
        return parent.type == "argument_list"
    if parent.type != "apply":
        return False
    arg = parent.child_by_field_name("argument")
    return arg is not None and arg.start_byte == node.start_byte \
        and arg.end_byte == node.end_byte


def _n_statement(node, lang):
    t = node.type
    if lang == "rust":
        return t in ("expression_statement", "let_declaration",
                     "empty_statement")
    if lang == "java":
        return t.endswith("_statement") or t == "local_variable_declaration"
    if lang == "go":
        return t.endswith("_statement") or t in (
            "var_declaration", "const_declaration", "short_var_declaration",
            "type_declaration")
    return False


def _n_literal(node, lang):
    if node.type in ("char_literal", "character_literal", "rune_literal",
                     "char"):
        return lang != "haskell" or node.parent is not None
    return any(node.type in _NT[k].get(lang, ()) for k in _LITERAL_KEYS) \
        or (lang == "go" and node.type == "composite_literal")


def _n_array_literal(node, lang):
    if lang == "go":
        if node.type != "composite_literal":
            return False
        typ = node.child_by_field_name("type")
        return typ is not None and typ.type in (
            "slice_type", "array_type", "implicit_length_array_type")
    return node.type in _NT["array_literal"].get(lang, ())


def _n_object_literal(node, lang):
    if lang == "go":
        return node.type == "composite_literal" \
            and not _n_array_literal(node, lang)
    return node.type in _NT["object_literal"].get(lang, ())


def _n_access_modifier(node, lang):
    if lang == "java":
        return (node.type in ("public", "private", "protected")
                and node.parent is not None and node.parent.type == "modifiers")
    return node.type in _NT["access_modifier"].get(lang, ())


def _n_operator(node, lang):
    if lang == "haskell":
        return node.type in ("operator", "constructor_operator")
    return _is_operator(node, lang)


_N_PREDICATES = {
    "function_declaration": _n_function,
    "method_declaration": _n_method,
    "interface_declaration": _n_interface,
    "struct_declaration": _n_struct,
    "variable_declaration": _n_variable,
    "constant_declaration": _n_constant,
    "definition": _n_definition,
    "declaration": _n_declaration,
    "parameter": _n_parameter,
    "argument": _n_argument,
    "statement": _n_statement,
    "expression": lambda node, lang: node.type in _N_EXPRESSIONS[lang],
    "literal": _n_literal,
    "array_literal": _n_array_literal,
    "object_literal": _n_object_literal,
    "access_modifier": _n_access_modifier,
    "operator": _n_operator,
}


def _new_lang_predicate(selector):
    if selector in _N_PREDICATES:
        return _N_PREDICATES[selector]
    types = _NT.get(selector, {})
    return lambda node, lang: node.type in types.get(lang, ())


def _predicate(selector):
    new_pred = _new_lang_predicate(selector)
    if selector in _PREDICATES:
        old_pred = _PREDICATES[selector]
    else:
        types = _T[selector]
        old_pred = lambda node, lang: node.type in types.get(lang, ())

    def pred(node, lang):
        if lang in NEW_LANGS:
            return new_pred(node, lang)
        return old_pred(node, lang)
    return pred


# --------------------------------------------------------------------------
# Parsing / searching
# --------------------------------------------------------------------------

class SourceTree:
    """Parsed source with byte -> character offset conversion."""

    def __init__(self, text, lang):
        self.lang = lang
        self.text = text
        data = text.encode("utf-8", "surrogatepass")
        self.tree = _parser(lang).parse(data)
        if len(data) == len(text):
            self._b2c = None
        else:
            b2c = [0] * (len(data) + 1)
            b = 0
            for i, ch in enumerate(text):
                n = len(ch.encode("utf-8", "surrogatepass"))
                for k in range(n):
                    b2c[b + k] = i
                b += n
            b2c[b] = len(text)
            self._b2c = b2c

    def char_offset(self, byte_offset):
        return byte_offset if self._b2c is None else self._b2c[byte_offset]

    def iter_nodes(self):
        """All nodes (named and anonymous) in document order."""
        cursor = self.tree.walk()
        while True:
            yield cursor.node
            if cursor.goto_first_child():
                continue
            while not cursor.goto_next_sibling():
                if not cursor.goto_parent():
                    return


def find_selector(source_tree, selector):
    """Yield (start_char, end_char) of nodes matching `selector`."""
    pred = _predicate(selector)
    lang = source_tree.lang
    text = source_tree.text
    # Operators (and Java access modifiers) are anonymous tree-sitter nodes.
    want_named = selector != "operator" and not (
        selector == "access_modifier" and lang == "java")
    seen = set()
    for node in source_tree.iter_nodes():
        if node.type == "ERROR" or node.is_missing:
            continue
        if want_named and not node.is_named:
            continue
        if pred(node, lang):
            start = source_tree.char_offset(node.start_byte)
            end = source_tree.char_offset(node.end_byte)
            # Some nodes (e.g. preprocessor lines) include the trailing newline.
            while end > start and text[end - 1] in " \t\r\n":
                end -= 1
            span = (start, end)
            if span in seen:
                continue
            seen.add(span)
            yield span
