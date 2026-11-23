#!/bin/sh
cd "$(dirname "$0")"
P="../../.venv/bin/python ../../logql.py"
S="--source a=a.ndjson --source b=b.ndjson --source c=c.ndjson"
q() { echo "== $1"; shift; $P "$@"; echo "exit=$?"; }
q 1 $S --query 'SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.a.req) AS b_count FROM a'
q 2 $S --query 'SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND b.status >= 500]'
q 3 $S --query 'SELECT a.id FROM a WHERE a.latency_ms <= EVERYWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]'
q 4 $S --query 'SELECT a.id,
       POCKET(SELECT COUNT(*) FROM b
              GLOSS { req_key := UPTREE.a.req }
              WHERE b.rid = CANON.req_key) AS n
FROM a'
q in $S --query 'SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid FROM b WHERE b.status = 200]'
q any $S --query 'SELECT a.id FROM a WHERE a.latency_ms > EITHERWISE POCKET[SELECT c.slo_ms FROM c WHERE c.route = UPTREE.a.route]'
q noas $S --query 'SELECT a.id, POCKET( SELECT MAX(b.p95) FROM b WHERE b.rid = UPTREE.a.req ) FROM a'
q nest $S --query 'SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b WHERE b.rid = UPTREE.a.req AND BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = UPTREE.a.route]]'
q tags $S --query 'SELECT a.id FROM a WHERE a.tags AMONGST POCKET[SELECT a.tags FROM a WHERE a.id = 1]'
q scal $S --query 'SELECT a.id FROM a WHERE a.latency_ms > POCKET(SELECT AVG(a.latency_ms) FROM a)'
q multi $S --query 'SELECT a.id, POCKET(SELECT b.status FROM b WHERE b.rid = UPTREE.a.req) AS s FROM a'
q twocol $S --query 'SELECT a.id FROM a WHERE a.req AMONGST POCKET[SELECT b.rid, b.host FROM b]'
q badup $S --query 'SELECT a.id FROM a WHERE a.id = UPTREE.z.id'
q badup2 $S --query 'SELECT a.id, POCKET(SELECT COUNT(*) FROM b WHERE b.rid = UPTREE.c.req) AS x FROM a'
q tblsel $S --query 'SELECT POCKET[SELECT b.rid FROM b] FROM a'
q unterminated $S --query 'SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT b.rid FROM b'
q join $S --query 'SELECT a.id, b.host, POCKET(SELECT COUNT(*) FROM c WHERE c.route = UPTREE.a.route) AS nc FROM a CONFLATE b UPON a.req = b.rid WHERE b.status = POCKET(SELECT MAX(b.status) FROM b WHERE b.rid = UPTREE.b.rid)'
q grp $S --query 'SELECT a.route, COUNT(*) AS n, POCKET(SELECT COUNT(*) FROM c WHERE c.route = UPTREE.a.route) AS nc FROM a GROUP BY a.route'
q glossscope $S --query 'SELECT a.id, CANON.r FROM a GLOSS { r := a.route } WHERE BEHOLDS POCKET[SELECT c.route FROM c WHERE c.route = CANON.r]'
q exstar $S --query 'SELECT a.id FROM a WHERE BEHOLDS POCKET[SELECT * FROM c WHERE c.route = UPTREE.a.route]'
q badflag $S --bogus x --query 'SELECT a.id FROM a'
