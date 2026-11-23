"""Generic AST node selectors mapped onto tree-sitter grammars."""
from pattern_match import get_parser

PY, JS, CPP = "python", "javascript", "cpp"
RS, JAVA, GO, HS = "rust", "java", "go", "haskell"
NEW_LANGS = (RS, JAVA, GO, HS)

_PARAM_PARENTS = {"parameters", "lambda_parameters", "formal_parameters", "parameter_list"}
_ARG_PARENTS = {"argument_list", "arguments"}
_COMMENTS = {"comment", "html_comment", "line_comment", "block_comment", "haddock"}


def _t(py=(), js=(), cpp=()):
    out = {PY: set(py), JS: set(js), CPP: set(cpp)}
    for lang in NEW_LANGS:
        out[lang] = set()
    return out


STRING = _t(["string"], ["string", "template_string"], ["string_literal", "raw_string_literal", "char_literal"])
NUMERIC = _t(["integer", "float"], ["number"], ["number_literal"])
BOOLEAN = _t(["true", "false"], ["true", "false"], ["true", "false"])
NULL = _t(["none"], ["null", "undefined"], ["null"])
ARRAY = _t(["list", "tuple", "set"], ["array"], ["initializer_list"])
OBJECT = _t(["dictionary"], ["object"], [])

CALL = _t(["call"], ["call_expression", "new_expression"], ["call_expression"])
MEMBER = _t(["attribute"], ["member_expression"], ["field_expression"])
SUBSCRIPT = _t(["subscript"], ["subscript_expression"], ["subscript_expression"])
BINARY = _t(["binary_operator", "boolean_operator", "comparison_operator"], ["binary_expression"], ["binary_expression"])
UNARY = _t(["unary_operator", "not_operator"], ["unary_expression", "update_expression"],
           ["unary_expression", "update_expression", "pointer_expression"])
COND = _t(["conditional_expression"], ["ternary_expression"], ["conditional_expression"])
ASSIGN = _t(["assignment", "augmented_assignment", "named_expression"],
            ["assignment_expression", "augmented_assignment_expression"], ["assignment_expression"])
IDENT = _t(["identifier"],
           ["identifier", "property_identifier", "shorthand_property_identifier",
            "private_property_identifier", "shorthand_property_identifier_pattern", "statement_identifier"],
           ["identifier", "field_identifier", "type_identifier", "namespace_identifier"])

FUNCTION = _t(["function_definition"], ["function_declaration", "generator_function_declaration"],
              ["function_definition"])
CLASS = _t(["class_definition"], ["class_declaration", "class"], ["class_specifier"])
STRUCT = _t([], [], ["struct_specifier", "union_specifier"])
ENUM = _t([], [], ["enum_specifier"])
VARDECL = _t([], ["lexical_declaration", "variable_declaration"], ["declaration"])
TYPEDECL = _t(["type_alias_statement"], [], ["type_definition", "alias_declaration"])
IMPORT = _t(["import_statement", "import_from_statement", "future_import_statement"],
            ["import_statement"], ["preproc_include"])
PROGRAM = _t(["module"], ["program"], ["translation_unit"])


def _union(*maps):
    out = _t()
    for mp in maps:
        for lang in out:
            out[lang] |= mp[lang]
    return out


LITERAL = _union(STRING, NUMERIC, BOOLEAN, NULL, ARRAY, OBJECT)
EXPRESSION = _union(
    LITERAL, CALL, MEMBER, SUBSCRIPT, BINARY, UNARY, COND, ASSIGN,
    _t(["lambda", "await", "list_comprehension", "dictionary_comprehension", "set_comprehension",
        "generator_expression", "parenthesized_expression", "identifier"],
       ["arrow_function", "function_expression", "await_expression", "parenthesized_expression",
        "sequence_expression", "identifier", "this", "yield_expression"],
       ["lambda_expression", "cast_expression", "parenthesized_expression", "sizeof_expression",
        "new_expression", "delete_expression", "identifier", "this", "comma_expression"]),
)


def _is_const_decl(node, lang):
    if lang == JS:
        return node.type == "lexical_declaration" and node.child(0) is not None and node.child(0).type == "const"
    if lang == CPP:
        if node.type != "declaration":
            return False
        for ch in node.children:
            if ch.type == "type_qualifier" and ch.text in (b"const", b"constexpr"):
                return True
        return False
    return False


def _in_class_body(node):
    parent = node.parent
    if parent is not None and parent.type == "decorated_definition":
        parent = parent.parent
    return parent is not None and parent.type in ("block", "class_body", "field_declaration_list") and \
        parent.parent is not None and parent.parent.type in (
            "class_definition", "class_declaration", "class", "class_specifier", "struct_specifier")


def _is_method(node, lang):
    if lang == JS:
        return node.type == "method_definition"
    if lang == PY:
        return node.type == "function_definition" and _in_class_body(node)
    if lang == CPP:
        if node.type == "function_definition" and _in_class_body(node):
            return True
        if node.type == "field_declaration" and _in_class_body(node):
            return any(ch.type == "function_declarator" for ch in node.children)
    return False


def _is_statement(node, lang):
    t = node.type
    if t.endswith("_statement") and t not in ("case_statement",):
        return True
    if lang == JS and t in ("lexical_declaration", "variable_declaration"):
        return node.parent is not None and node.parent.type not in ("for_statement", "for_in_statement")
    if lang == CPP:
        if t == "for_range_loop":
            return True
        if t == "declaration":
            return node.parent is not None and node.parent.type == "compound_statement"
    return False


def _is_parameter(node, lang):
    p = node.parent
    return node.is_named and p is not None and p.type in _PARAM_PARENTS and node.type not in _COMMENTS


def _is_argument(node, lang):
    p = node.parent
    return node.is_named and p is not None and p.type in _ARG_PARENTS and node.type not in _COMMENTS


def _is_operator(node, lang):
    if node.is_named:
        return False
    p = node.parent
    if p is None:
        return False
    for i in range(p.child_count):
        if p.child(i) == node:
            return p.field_name_for_child(i) in ("operator", "operators")
    return False


def _types(mp):
    return lambda node, lang: node.type in mp[lang]


def _field_decl(node, lang):
    if lang == JS:
        return node.type == "field_definition"
    if lang == CPP:
        return node.type == "field_declaration" and not any(
            ch.type == "function_declarator" for ch in node.children)
    if lang == PY:
        # class-level assignments
        if node.type != "expression_statement":
            return False
        return _in_class_body(node) and node.named_child_count > 0 and node.named_children[0].type == "assignment"
    return False


SELECTORS = {
    "program": _types(PROGRAM),
    "module": _types(PROGRAM),
    "namespace": _types(_t([], [], ["namespace_definition"])),
    "import": _types(IMPORT),
    "export": _types(_t([], ["export_statement"], [])),
    "declaration": _types(_union(FUNCTION, CLASS, VARDECL, TYPEDECL,
                                 _t(["decorated_definition"], ["method_definition", "field_definition"],
                                    ["field_declaration", "namespace_definition", "template_declaration"]))),
    "definition": _types(_union(FUNCTION, CLASS, _t([], ["method_definition"], ["namespace_definition"]))),
    "variable_declaration": _types(VARDECL),
    "constant_declaration": _is_const_decl,
    "type_declaration": _types(_union(TYPEDECL, CLASS, STRUCT, ENUM)),
    "function_declaration": _types(FUNCTION),
    "method_declaration": _is_method,
    "class_declaration": _types(CLASS),
    "interface_declaration": lambda node, lang: False,
    "struct_declaration": _types(STRUCT),
    "enum_declaration": _types(ENUM),
    "field_declaration": _field_decl,
    "type": _types(_t(["type"], [], ["primitive_type", "type_identifier", "sized_type_specifier",
                                      "template_type", "type_descriptor"])),
    "generic_type": _types(_t(["generic_type"], [], ["template_type"])),
    "parameter": _is_parameter,
    "argument": _is_argument,
    "block": _types(_t(["block"], ["statement_block"], ["compound_statement"])),
    "statement": _is_statement,
    "return_statement": _types(_t(["return_statement"], ["return_statement"], ["return_statement"])),
    "throw_statement": _types(_t(["raise_statement"], ["throw_statement"], ["throw_statement"])),
    "break_statement": _types(_t(["break_statement"], ["break_statement"], ["break_statement"])),
    "continue_statement": _types(_t(["continue_statement"], ["continue_statement"], ["continue_statement"])),
    "if_statement": _types(_t(["if_statement"], ["if_statement"], ["if_statement"])),
    "else_clause": _types(_t(["else_clause"], ["else_clause"], ["else_clause"])),
    "switch_statement": _types(_t(["match_statement"], ["switch_statement"], ["switch_statement"])),
    "case_clause": _types(_t(["case_clause"], ["switch_case", "switch_default"], ["case_statement"])),
    "for_statement": _types(_t(["for_statement"], ["for_statement", "for_in_statement"],
                               ["for_statement", "for_range_loop"])),
    "while_statement": _types(_t(["while_statement"], ["while_statement"], ["while_statement"])),
    "do_while_statement": _types(_t([], ["do_statement"], ["do_statement"])),
    "try_statement": _types(_t(["try_statement"], ["try_statement"], ["try_statement"])),
    "catch_clause": _types(_t(["except_clause", "except_group_clause"], ["catch_clause"], ["catch_clause"])),
    "finally_clause": _types(_t(["finally_clause"], ["finally_clause"], [])),
    "expression": _types(EXPRESSION),
    "assignment_expression": _types(ASSIGN),
    "call_expression": _types(CALL),
    "member_expression": _types(MEMBER),
    "subscript_expression": _types(SUBSCRIPT),
    "binary_expression": _types(BINARY),
    "unary_expression": _types(UNARY),
    "conditional_expression": _types(COND),
    "literal": _types(LITERAL),
    "string_literal": _types(STRING),
    "numeric_literal": _types(NUMERIC),
    "boolean_literal": _types(BOOLEAN),
    "null_literal": _types(NULL),
    "array_literal": _types(ARRAY),
    "object_literal": _types(OBJECT),
    "annotation": _types(_t(["type"], [], [])),
    "decorator": _types(_t(["decorator"], ["decorator"], [])),
    "attribute": _types(_t([], [], ["attribute_declaration"])),
    "access_modifier": _types(_t([], [], ["access_specifier"])),
    "operator": _is_operator,
    "identifier": _types(IDENT),
    "comment": _types(_t(["comment"], ["comment", "html_comment"], ["comment"])),
}


def _w(rs=(), java=(), go=(), hs=()):
    return {RS: set(rs), JAVA: set(java), GO: set(go), HS: set(hs)}


_N_STRING = _w(["string_literal", "raw_string_literal", "char_literal"],
               ["string_literal", "character_literal", "text_block"],
               ["interpreted_string_literal", "raw_string_literal", "rune_literal"],
               ["string", "char"])
_N_NUMERIC = _w(["integer_literal", "float_literal"],
                ["decimal_integer_literal", "hex_integer_literal", "octal_integer_literal",
                 "binary_integer_literal", "decimal_floating_point_literal", "hex_floating_point_literal"],
                ["int_literal", "float_literal", "imaginary_literal"],
                ["integer", "float"])
_N_BOOLEAN = _w(["boolean_literal"], ["true", "false"], ["true", "false"], [])
_N_NULL = _w([], ["null_literal"], ["nil"], [])
_N_ARRAY = _w(["array_expression", "tuple_expression"], ["array_initializer"], [], ["list", "tuple"])
_N_OBJECT = _w(["struct_expression"], [], ["composite_literal"], ["record"])
_N_CALL = _w(["call_expression", "macro_invocation"], ["method_invocation", "object_creation_expression"],
             ["call_expression"], ["apply"])
_N_MEMBER = _w(["field_expression"], ["field_access"], ["selector_expression"], [])
_N_SUBSCRIPT = _w(["index_expression"], ["array_access"], ["index_expression"], [])
_N_BINARY = _w(["binary_expression"], ["binary_expression"], ["binary_expression"], ["infix"])
_N_UNARY = _w(["unary_expression", "reference_expression"], ["unary_expression", "update_expression"],
              ["unary_expression"], ["negation"])
_N_COND = _w([], ["ternary_expression"], [], ["conditional"])
_N_ASSIGN = _w(["assignment_expression", "compound_assignment_expr"], ["assignment_expression"],
               ["assignment_statement", "short_var_declaration", "inc_statement", "dec_statement"], [])
_N_IDENT = _w(["identifier", "field_identifier", "type_identifier"], ["identifier", "type_identifier"],
              ["identifier", "field_identifier", "type_identifier", "package_identifier"],
              ["variable", "constructor"])
_N_FUNCTION = _w(["function_item"], ["method_declaration", "constructor_declaration"],
                 ["function_declaration", "method_declaration"], [])
_N_CLASS = _w([], ["class_declaration", "record_declaration"], [], ["class"])
_N_STRUCT = _w(["struct_item", "union_item"], [], [], ["data_type", "newtype"])
_N_ENUM = _w(["enum_item"], ["enum_declaration"], [], [])
_N_INTERFACE = _w(["trait_item"], ["interface_declaration"], [], ["class"])
_N_VARDECL = _w(["let_declaration", "static_item"], ["local_variable_declaration"],
                ["var_declaration", "short_var_declaration"], [])
_N_CONST = _w(["const_item"], [], ["const_declaration"], [])
_N_TYPEDECL = _w(["type_item"], [], ["type_declaration"], ["type_synonym", "type_family"])
_N_IMPORT = _w(["use_declaration", "extern_crate_declaration"], ["import_declaration"],
               ["import_declaration"], ["import"])
_N_PROGRAM = _w(["source_file"], ["program"], ["source_file"], ["haskell"])


def _wunion(*maps):
    out = _w()
    for mp in maps:
        for lang in out:
            out[lang] |= mp[lang]
    return out


_N_LITERAL = _wunion(_N_STRING, _N_NUMERIC, _N_BOOLEAN, _N_NULL, _N_ARRAY, _N_OBJECT)
_N_EXPRESSION = _wunion(
    _N_LITERAL, _N_CALL, _N_MEMBER, _N_SUBSCRIPT, _N_BINARY, _N_UNARY, _N_COND, _N_ASSIGN,
    _w(["closure_expression", "await_expression", "parenthesized_expression", "identifier",
        "if_expression", "match_expression", "block", "try_expression", "type_cast_expression",
        "range_expression", "self"],
       ["lambda_expression", "parenthesized_expression", "identifier", "this", "cast_expression",
        "instanceof_expression", "switch_expression", "method_reference"],
       ["func_literal", "parenthesized_expression", "identifier", "type_assertion_expression",
        "type_conversion_expression", "slice_expression"],
       ["lambda", "parens", "variable", "let_in", "case", "do", "list_comprehension"]),
)

_EXTRA = {
    "program": _N_PROGRAM,
    "module": _wunion(_N_PROGRAM, _w(["mod_item"], [], [], [])),
    "namespace": _w(["mod_item"], ["package_declaration"], ["package_clause"], ["header"]),
    "import": _N_IMPORT,
    "export": _w([], [], [], ["exports"]),
    "declaration": _wunion(_N_FUNCTION, _N_CLASS, _N_STRUCT, _N_ENUM, _N_INTERFACE, _N_VARDECL, _N_CONST,
                           _N_TYPEDECL, _w(["impl_item", "mod_item", "function_signature_item"],
                                           ["field_declaration"], [], ["signature", "instance"])),
    "definition": _wunion(_N_FUNCTION, _N_CLASS, _N_STRUCT, _N_ENUM, _N_INTERFACE,
                          _w(["impl_item", "mod_item"], [], [], ["instance"])),
    "variable_declaration": _N_VARDECL,
    "constant_declaration": _N_CONST,
    "type_declaration": _wunion(_N_TYPEDECL, _N_CLASS, _N_STRUCT, _N_ENUM, _N_INTERFACE),
    "function_declaration": _N_FUNCTION,
    "class_declaration": _N_CLASS,
    "interface_declaration": _N_INTERFACE,
    "struct_declaration": _N_STRUCT,
    "enum_declaration": _N_ENUM,
    "field_declaration": _w(["field_declaration"], ["field_declaration"], ["field_declaration"], ["field"]),
    "type": _w(["primitive_type", "type_identifier", "generic_type", "reference_type", "array_type"],
               ["integral_type", "floating_point_type", "boolean_type", "void_type", "type_identifier",
                "generic_type", "array_type"],
               ["type_identifier", "qualified_type", "pointer_type", "slice_type", "map_type", "array_type"],
               ["name"]),
    "generic_type": _w(["generic_type"], ["generic_type"], ["generic_type"], []),
    "block": _w(["block"], ["block"], ["block"], ["do"]),
    "return_statement": _w(["return_expression"], ["return_statement"], ["return_statement"], []),
    "throw_statement": _w([], ["throw_statement"], [], []),
    "break_statement": _w(["break_expression"], ["break_statement"], ["break_statement"], []),
    "continue_statement": _w(["continue_expression"], ["continue_statement"], ["continue_statement"], []),
    "if_statement": _w(["if_expression"], ["if_statement"], ["if_statement"], ["conditional"]),
    "else_clause": _w(["else_clause"], [], [], []),
    "switch_statement": _w(["match_expression"], ["switch_expression"],
                           ["expression_switch_statement", "type_switch_statement", "select_statement"],
                           ["case"]),
    "case_clause": _w(["match_arm"], ["switch_block_statement_group", "switch_rule"],
                      ["expression_case", "type_case", "default_case", "communication_case"], ["alternative"]),
    "for_statement": _w(["for_expression"], ["for_statement", "enhanced_for_statement"], ["for_statement"], []),
    "while_statement": _w(["while_expression", "loop_expression"], ["while_statement"], [], []),
    "do_while_statement": _w([], ["do_statement"], [], []),
    "try_statement": _w([], ["try_statement", "try_with_resources_statement"], [], []),
    "catch_clause": _w([], ["catch_clause"], [], []),
    "finally_clause": _w([], ["finally_clause"], [], []),
    "expression": _N_EXPRESSION,
    "assignment_expression": _N_ASSIGN,
    "call_expression": _N_CALL,
    "member_expression": _N_MEMBER,
    "subscript_expression": _N_SUBSCRIPT,
    "binary_expression": _N_BINARY,
    "unary_expression": _N_UNARY,
    "conditional_expression": _N_COND,
    "literal": _N_LITERAL,
    "string_literal": _N_STRING,
    "numeric_literal": _N_NUMERIC,
    "boolean_literal": _N_BOOLEAN,
    "null_literal": _N_NULL,
    "array_literal": _N_ARRAY,
    "object_literal": _N_OBJECT,
    "annotation": _w([], ["annotation", "marker_annotation"], [], ["signature"]),
    "decorator": _w(["attribute_item"], ["annotation", "marker_annotation"], [], []),
    "attribute": _w(["attribute_item", "inner_attribute_item"], [], [], ["pragma"]),
    "access_modifier": _w(["visibility_modifier"], ["modifiers"], [], []),
    "identifier": _N_IDENT,
    "comment": _w(["line_comment", "block_comment"], ["line_comment", "block_comment"], ["comment"],
                  ["comment", "haddock"]),
}


def _is_method_new(node, lang):
    if lang == RS:
        p = node.parent
        return node.type == "function_item" and p is not None and p.type == "declaration_list" and \
            p.parent is not None and p.parent.type in ("impl_item", "trait_item")
    if lang == JAVA:
        return node.type in ("method_declaration", "constructor_declaration")
    if lang == GO:
        return node.type == "method_declaration"
    return False


def _is_function_new(node, lang):
    # Haskell `function` nodes are also used for function *types*; only
    # count equations/bindings that are declarations.
    return lang == HS and node.type in ("function", "bind") and node.parent is not None and \
        node.parent.type in ("declarations", "local_binds", "class_declarations", "instance_declarations")


def _is_statement_new(node, lang):
    if lang == RS:
        return node.type in ("expression_statement", "let_declaration")
    if lang == JAVA:
        return node.type == "local_variable_declaration"
    if lang == GO:
        return node.type in ("short_var_declaration", "var_declaration", "const_declaration") and \
            node.parent is not None and node.parent.type in ("block", "statement_list")
    if lang == HS:
        return node.type in ("exp", "bind") and node.parent is not None and node.parent.type == "do"
    return False


def _go_type_decl_of(kind):
    """Go `type X struct {...}` / `type X interface {...}`: report the declaration
    (or the individual spec inside a grouped `type ( ... )` declaration)."""

    def spec_kind(spec):
        t = spec.child_by_field_name("type")
        return t.type if t is not None else None

    def pred(node, lang):
        if lang != GO:
            return False
        if node.type == "type_declaration":
            specs = [c for c in node.named_children if c.type == "type_spec"]
            return len(specs) == 1 and len(node.named_children) == 1 and spec_kind(specs[0]) == kind
        if node.type == "type_spec":
            p = node.parent
            if p is None or p.type != "type_declaration":
                return False
            if len(p.named_children) == 1:
                return False
            return spec_kind(node) == kind
        return False
    return pred


_go_struct = _go_type_decl_of("struct_type")
_go_interface = _go_type_decl_of("interface_type")


def _go_struct_or_interface(node, lang):
    return _go_struct(node, lang) or _go_interface(node, lang)


def _any(*preds):
    return lambda node, lang: any(p(node, lang) for p in preds)


_EXTRA_PRED = {
    "method_declaration": _is_method_new,
    "statement": _is_statement_new,
    "function_declaration": _is_function_new,
    "declaration": _is_function_new,
    "definition": _any(_is_function_new, _go_struct_or_interface),
    "struct_declaration": _go_struct,
    "interface_declaration": _go_interface,
}


def _extend(name, base):
    types = _EXTRA.get(name)
    extra_pred = _EXTRA_PRED.get(name)

    def pred(node, lang):
        if lang in NEW_LANGS:
            if types is not None and node.type in types[lang]:
                return True
            if extra_pred is not None and extra_pred(node, lang):
                return True
        return base(node, lang)
    return pred


SELECTORS = {name: _extend(name, base) for name, base in SELECTORS.items()}


def find_nodes(selector, lang, data):
    """Yield (start_byte, end_byte) for nodes matching `selector` in UTF-8 bytes `data`."""
    pred = SELECTORS[selector]
    tree = get_parser(lang).parse(data)
    seen = set()
    out = []
    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        if pred(node, lang):
            start, end = node.start_byte, node.end_byte
            # Trim trailing whitespace that some grammars include (e.g. C++ comments).
            while end > start and data[end - 1:end] in (b"\n", b"\r", b" ", b"\t"):
                end -= 1
            while start < end and data[start:start + 1] in (b"\n", b"\r", b" ", b"\t"):
                start += 1
            key = (start, end)
            if key not in seen:
                seen.add(key)
                out.append(key)
        stack.extend(reversed(node.children))
    return out
