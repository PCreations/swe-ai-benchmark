#!/bin/sh
cd "$(dirname "$0")"
P="../../.venv/bin/python ../../logql.py"
S="--source a=a.ndjson --source b=b.ndjson"
q() { echo "== $1"; shift; $P "$@"; echo "exit=$?"; }
q 1 $S --query 'SELECT CANON.ip, CANON.route FROM a GLOSS { ip := a.client.ip | a.http.client_ip | a.ip, route := a.route | a.path }'
q 2 $S --query 'SELECT CANON.route AS r FROM a GLOSS { route := a.foo | a.bar DEFAULT "/unknown" }'
q 3 $S --query 'SELECT CANON.route AS r, COUNT(*) AS n, SUM(a.bytes) AS total FROM a GLOSS { route := a.route | a.path } GROUP BY CANON.route'
q 4 $S --query 'SELECT a.id, b.rid FROM a GLOSS { ip := a.client.ip | a.http.client_ip | a.ip } CONFLATE INTERSECTING b UPON CANON.ip = b.edge_client_ip'
q 5 --source a=s.ndjson --query 'SELECT a.id, CANON.route FROM a GLOSS STRICT { route := a.route | a.path }'
q 6 $S --query 'SELECT CANON.path AS p, COUNT(*) AS n FROM a GLOSS { path := a.path | b.http.path } CONFLATE PRESERVING LEFT b UPON a.client.ip = b.edge_client_ip GROUP BY CANON.path'
q 7a $S --query 'SELECT CANON.user FROM a'
q 7b $S --query 'SELECT CANON.* FROM a GLOSS { x := a.id }'
q 7c $S --query 'SELECT a.id FROM a GLOSS { ip := a.ip, ip := a.x }'
q 7d $S --query 'SELECT a.id FROM a GLOSS { ip := z.ip }'
q 8 --source a=ka.ndjson --source b=kb.ndjson --query 'SELECT UNIQUE(CANON.k) AS ks, COUNT(*) AS n FROM a GLOSS { k := a.k | b.obj, ko := b.k | a.k } CONFLATE PRESERVING LEFT b UPON CANON.k = CANON.ko'
q w1 $S --query 'SELECT a.id FROM a WHERE CANON.route = "/a" GLOSS { route := a.route | a.path }'
q w2 $S --query 'SELECT a.id FROM a WHERE CANON.p = "/a" GLOSS { p := a.path | b.http.path } CONFLATE b UPON a.id = b.rid'
q log --log-file a.ndjson --query 'SELECT id, CANON.r FROM logs GLOSS { r := logs.route | logs.path }'
