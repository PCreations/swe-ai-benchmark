"""QA round 2 for checkpoint 8: regressions in checkpoint-2 helper functions.

QA saw HTTP 500 for "additional helper functions", "helper functions gjson
regex and hmac" and "regex find all submatch index ordering / no match".
Rendering these templates in-process shows that `regexFindAllSubmatchIndex`,
`hmacSHA1` and `hmacSHA512` are not defined, which makes the reply template
fail (500). Expected values follow Go's regexp / crypto/hmac semantics.
"""
import hashlib
import hmac

import pytest

MEM_ENV = {"HM_REDIS_TYPE": "memory"}


def _mock(body_template):
    return (
        "- key: t\n"
        "  expect:\n"
        "    http:\n"
        "      method: POST\n"
        "      path: /t\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: '%s'\n"
    ) % body_template.replace("'", "''")


def _render(start_server, template, data):
    srv = start_server({"a.yaml": _mock(template)}, env=MEM_ENV)
    r = srv.request("POST", "/t", body=data.encode("utf-8"),
                    headers={"Content-Type": "text/plain"})
    assert r.status == 200, r.text
    return r.text


def test_regex_find_all_submatch_index_ordering(start_server):
    out = _render(start_server,
                  '{{ $m := regexFindAllSubmatchIndex `(\\w+)-(\\d+)` .HTTPBody -1 }}'
                  '{{ len $m }}|{{ first $m }}|{{ last $m }}',
                  "ab-1 cd-2")
    assert out == "2|[0 4 0 2 3 4]|[5 9 5 7 8 9]"


def test_regex_find_all_submatch_index_no_match(start_server):
    out = _render(start_server,
                  '{{ $m := regexFindAllSubmatchIndex `zzz(\\d+)` .HTTPBody -1 }}'
                  '[{{ len $m }}]',
                  "abc")
    assert out == "[0]"


@pytest.mark.parametrize("func,algo", [("hmacSHA1", hashlib.sha1),
                                       ("hmacSHA512", hashlib.sha512)])
def test_hmac_helper_variants_with_gjson(start_server, func, algo):
    out = _render(start_server,
                  '{{ %s "k" (gJsonPath "order.id" .HTTPBody) }}' % func,
                  '{"order":{"id":"ord-77"}}')
    assert out == hmac.new(b"k", b"ord-77", algo).hexdigest()
