"""Every node type referenced by the selector map must exist in its grammar
(new-language entries; a typo would silently never match)."""
import sys
from pathlib import Path

import pytest
import tree_sitter

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import pattern_matcher  # noqa: E402
import selectors_map  # noqa: E402


@pytest.mark.parametrize("lang", ["rust", "java", "go", "haskell"])
def test_selector_node_types_exist(lang):
    language = tree_sitter.Language(pattern_matcher._LANGUAGE_FACTORIES[lang]())
    kinds = {language.node_kind_for_id(i) for i in range(language.node_kind_count)}
    missing = sorted(
        (sel, t) for sel, m in selectors_map._BASE.items() for t in m[lang] if t not in kinds
    )
    assert missing == []


def test_lone_metavariable_captures_all_go_arguments():
    variants = pattern_matcher.compile_pattern("f($ARGS)", "go")
    tree = pattern_matcher.get_parser("go").parse(b"package p\nfunc g() { f(1, 2, 3) }\n")
    (node, bindings), = pattern_matcher.find_matches(variants, tree)
    assert bindings["$ARGS"][0].text == b"1, 2, 3"
