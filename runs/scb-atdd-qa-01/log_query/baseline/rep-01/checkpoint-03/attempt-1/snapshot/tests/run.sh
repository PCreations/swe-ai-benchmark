#!/bin/sh
cd "$(dirname "$0")/data"
P="../../.venv/bin/python ../../logql.py"
S="--source a=a.ndjson --source b=b.ndjson --source c=c.ndjson"
q() { echo "== $1"; shift; $P "$@"; echo "exit=$?"; }
q 1 $S --query 'SELECT a.service, b.status, COUNT(*) AS n FROM a CONFLATE INTERSECTING b UPON a.req = b.req GROUP BY a.service, b.status'
q 2 $S --query 'SELECT a.*, b.status AS edge_status FROM a CONFLATE PRESERVING LEFT b UPON a.req = b.req'
q 3 $S --query 'SELECT b.edge_id, b.status FROM a CONFLATE PRESERVING RIGHT b UPON a.req = b.req'
q 4 $S --query 'SELECT a.id AS aid, b.edge_id AS bid FROM a CONFLATE PRESERVING BOTH b UPON a.req = b.req'
q 5 $S --query 'SELECT a.service, c.geo, COUNT(*) AS n, SUM(a.bytes) AS bytes_sum FROM a CONFLATE INTERSECTING b UPON a.req = b.req CONFLATE PRESERVING LEFT c UPON a.req = c.req GROUP BY a.service, c.geo'
q 6 --source a=sa.ndjson --source b=sb.ndjson --query 'SELECT a.id, b.rid FROM a CONFLATE INTERSECTING b UPON a.k = b.k'
q star-err $S --query 'SELECT * FROM a CONFLATE b UPON a.req = b.req'
q unqual $S --query 'SELECT service FROM a CONFLATE b UPON a.req = b.req'
q dupkey $S --query 'SELECT a.id AS x, b.status AS x FROM a CONFLATE b UPON a.req = b.req'
q dupstar $S --query 'SELECT a.*, a.id FROM a CONFLATE b UPON a.req = b.req'
q samealias $S --query 'SELECT a.id FROM a CONFLATE b UPON a.req = a.req'
q unknown $S --query 'SELECT a.id FROM a CONFLATE z UPON a.req = z.req'
q conflict --source a=a.ndjson --source a=b.ndjson --query 'SELECT * FROM a'
q legacy --log-file a.ndjson --query 'SELECT id FROM logs WHERE service = "web"'
q legacy-tbl --log-file a.ndjson --query 'SELECT id FROM foo'
q single-qual $S --query 'SELECT a.id, COUNT(*) AS n FROM a GROUP BY a.id'
q where $S --query 'SELECT a.id, b.status FROM a WHERE b.status > 300 CONFLATE b UPON a.req = b.req'
q badop $S --query 'SELECT a.id FROM a CONFLATE b UPON a.req != b.req'
q nosrc --query 'SELECT * FROM logs'
