import sys; sys.path.insert(0, '.')
from gotmpl import render, Header, GoStruct, TemplateError
h = Header(); h.add('x-token', 't1234')
ctx = GoStruct('Context', {'HTTPHeader': h, 'HTTPBody': '{"a":1}', 'HTTPPath': '/a/42?foo=bar', 'HTTPQueryString': 'foo=bar', 'L': [1,2,3], 'M': {'b': 2, 'a': 1}})
cases = [
 ('{{.HTTPHeader.Get "X-Token" | eq "t1234"}}', 'true'),
 ('{{.HTTPHeader.Get "X-Token" | ne "t1234"}}', 'false'),
 ('{{ .HTTPPath }}|{{.HTTPQueryString}}', '/a/42?foo=bar|foo=bar'),
 ('{{ if eq 1 2 }}a{{ else if eq 2 2 }}b{{ else }}c{{ end }}', 'b'),
 ('{{ range $i, $v := .L }}{{$i}}={{$v}},{{ end }}', '0=1,1=2,2=3,'),
 ('{{ range .M }}{{.}}{{ end }}', '12'),
 ('{{ $x := 5 }}{{ $x = add $x 1 }}{{ $x }}', '6'),
 ('{{ `raw "x"` }}', 'raw "x"'),
 ('a  {{- 1 -}}  b', 'a1b'),
 ('{{ printf "%s-%d-%05.2f-%v-%q" "a" 3 3.14159 true "x" }}', 'a-3-03.14-true-"x"'),
 ('{{ print 1 2 "a" 3 }}', '1 2a3'),
 ('{{ "a<b" | html }}|{{ js "a\'b" }}|{{ urlquery "a b&c" }}', 'a&lt;b|a\\\'b|a+b%26c'),
 ('{{ len .L }} {{ index .L 1 }} {{ index .M "a" }}', '3 2 1'),
 ('{{ upper "abc" }}{{ lower "ABC" }}{{ title "hello world" }}', 'ABCabcHello World'),
 ('{{ split "," "a,b" }}{{ (split "," "a,b")._1 }}', 'map[_0:a _1:b]b'),
 ('{{ splitList "," "a,b" | join "-" }}', 'a-b'),
 ('{{ repeat 3 "ab" }}{{ nospace " a b " }}{{ trim "  x " }}', 'ababababx'),
 ('{{ default "d" "" }}{{ default "d" "v" }}{{ empty "" }}{{ coalesce "" "c" }}{{ ternary "y" "n" true }}', 'dvtruecy'),
 ('{{ b64enc "hello" }} {{ b64dec "aGVsbG8=" }}', 'aGVsbG8= hello'),
 ('{{ add 1 2 3 }} {{ sub 5 7 }} {{ mul 2 3 }} {{ div 7 2 }} {{ div -7 2 }} {{ mod -7 3 }} {{ max 1 9 3 }} {{ min 4 2 }}', '6 -2 6 3 -3 -1 9 2'),
 ('{{ contains "ell" "hello" }}{{ hasPrefix "he" "hello" }}{{ hasSuffix "lo" "hello" }}{{ replace "l" "L" "hello" }}', 'truetruetrueheLLo'),
 ('{{ and 1 0 }} {{ or 0 "x" }} {{ not true }}', '0 x false'),
 ('{{ lt 1 2 }}{{ gt "b" "a" }}{{ le 2 2 }}{{ ge 1 2 }}', 'truetruetruefalse'),
 ('{{/* c */}}x{{- /* c */ -}} y', 'xy'),
 ('{{ with .M.a }}{{.}}{{end}}', '1'),
 ('{{ range $v := .L }}{{ if eq $v 2 }}{{ continue }}{{ end }}{{ $v }}{{ end }}', '13'),
 ('{{ define "x" }}X{{.}}{{ end }}{{ template "x" 5 }}', 'X5'),
 ('{{ toString 5 | printf "%s!" }}', '5!'),
 ('{{ 1.5 }} {{ 1e6 }} {{ 3.0 }}', '1.5 1e+06 3'),
 ('{{ len (uuidv4) }}', '36'),
 ('{{ env "HOME" | empty | not }}', 'true'),
 ('{{ println 1 2 }}', '1 2\n'),
 ('{{ .HTTPHeader }}', 'map[X-Token:[t1234]]'),
 ('{{ printf "%d" "x" }} {{ printf "%s" }}', '%!d(string=x) %!s(MISSING)'),
]
errs = ['{{ .Missing }}', '{{ $undef }}', '{{ nofunc 1 }}', '{{ eq 1 "a" }}', '{{ .M.zz }}', '{{ if }}', '{{ .HTTPBody.X }}']
fail = 0
for src, exp in cases:
    try: got = render(src, ctx)
    except Exception as e: got = 'ERR %r' % e
    if got != exp: fail += 1; print('FAIL', repr(src), repr(got), 'expected', repr(exp))
for src in errs:
    try: got = render(src, ctx); fail += 1; print('NOERR', src, repr(got))
    except TemplateError: pass
print('failures', fail)
