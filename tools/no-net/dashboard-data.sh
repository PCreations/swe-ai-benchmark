#!/bin/bash
# Writes .bench/dashboard/steps.json: one row per closed step of every pilot trajectory, as {rows, meta}.
# Usage: tools/no-net/dashboard-data.sh [database]   (default sf_pilot)
set -eu
cd "$(dirname "$0")/../.."
db="${1:-sf_pilot}"
export PGHOST="${PGHOST:-/var/run/postgresql}" PGUSER="${PGUSER:-root}"
mkdir -p .bench/dashboard
psql -d "$db" -AtX -v ON_ERROR_STOP=1 > .bench/dashboard/steps.json <<'SQL'
WITH s AS (
  SELECT trajectory_id, step,
    sum(price_usd) FILTER (WHERE scope = 'trajectory') AS cost_dev,
    sum(price_usd) FILTER (WHERE scope = 'trajectory' AND kind = 'split') AS cost_split,
    sum(price_usd) FILTER (WHERE scope = 'trajectory' AND kind = 'fix') AS cost_fix,
    sum(price_usd) FILTER (WHERE scope = 'po') AS cost_po,
    sum(price_usd) FILTER (WHERE scope = 'qa') AS cost_qa,
    sum(duration_ms) FILTER (WHERE scope = 'trajectory') / 60000.0 AS agent_min,
    count(*) FILTER (WHERE scope = 'po') AS po_questions
  FROM sf_sessions GROUP BY 1, 2),
u AS (
  SELECT se.trajectory_id, se.step,
    sum((mu.value->>'inputTokens')::bigint) AS tok_input,
    sum((mu.value->>'cacheCreationInputTokens')::bigint) AS tok_cache_write,
    sum((mu.value->>'cacheReadInputTokens')::bigint) AS tok_cache_read,
    sum((mu.value->>'outputTokens')::bigint) AS tok_output
  FROM sf_sessions se, jsonb_each(se.usage) mu WHERE se.scope = 'trajectory' AND jsonb_typeof(se.usage) = 'object' GROUP BY 1, 2),
m AS (
  SELECT trajectory_id, step,
    count(*) FILTER (WHERE channel = 'http' AND NOT passed) AS http_failed,
    count(*) FILTER (WHERE channel = 'ui' AND status = 'failed') AS ui_failed
  FROM sf_measures GROUP BY 1, 2),
mr AS (SELECT trajectory_id, step FROM sf_measure_runs WHERE label = 'trajectory' AND status = 'done'),
p AS (
  SELECT trajectory_id, step,
    max(price_usd) FILTER (WHERE kind = 'green') AS debt_usd,
    max(fix_turns) FILTER (WHERE kind = 'green') AS debt_fix_turns,
    max(price_usd) FILTER (WHERE kind = 'next') AS next_usd
  FROM sf_probes GROUP BY 1, 2),
i AS (SELECT trajectory_id, emitted_step AS step, count(DISTINCT incident_id) AS incidents FROM sf_incidents WHERE emitted GROUP BY 1, 2),
r AS (
  SELECT t.arm, t.repetition AS rep, st.step, st.key, st.step_type AS type, st.period, st.revision, st.tickets,
    round(coalesce(s.cost_dev, 0)::numeric, 4)::float AS cost_dev,
    round((coalesce(s.cost_dev, 0) / greatest(st.tickets, 1))::numeric, 4)::float AS cost_per_ticket,
    round(coalesce(s.cost_split, 0)::numeric, 4)::float AS cost_split,
    round(coalesce(s.cost_fix, 0)::numeric, 4)::float AS cost_fix,
    round(coalesce(s.cost_po, 0)::numeric, 4)::float AS cost_po,
    round(coalesce(s.cost_qa, 0)::numeric, 4)::float AS cost_qa,
    round(coalesce(s.agent_min, 0)::numeric, 1)::float AS agent_min,
    coalesce(s.po_questions, 0) AS po_questions,
    coalesce(u.tok_input, 0) AS tok_input, coalesce(u.tok_cache_write, 0) AS tok_cache_write, coalesce(u.tok_cache_read, 0) AS tok_cache_read, coalesce(u.tok_output, 0) AS tok_output,
    st.acceptance, st.fix_turns, (st.acceptance_green AND st.fix_turns = 0) AS green_first, st.acceptance_green AS green_final,
    CASE WHEN mr.step IS NULL THEN NULL ELSE coalesce(m.http_failed, 0) END AS http_failed,
    CASE WHEN mr.step IS NULL THEN NULL ELSE coalesce(m.ui_failed, 0) END AS ui_failed,
    coalesce(i.incidents, 0) AS incidents_received,
    (st.repo_stats->>'lines')::int AS code_lines, (st.repo_stats->>'test_lines')::int AS test_lines, (st.repo_stats->>'test_cases')::int AS test_cases,
    round(p.debt_usd::numeric, 4)::float AS debt_usd, p.debt_fix_turns, round(p.next_usd::numeric, 4)::float AS next_usd,
    to_char(st.closed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS closed_at,
    to_char(t.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS traj_started_at
  FROM sf_steps st JOIN sf_trajectories t USING (trajectory_id)
  LEFT JOIN s USING (trajectory_id, step) LEFT JOIN u USING (trajectory_id, step) LEFT JOIN m USING (trajectory_id, step) LEFT JOIN mr USING (trajectory_id, step)
  LEFT JOIN p USING (trajectory_id, step) LEFT JOIN i USING (trajectory_id, step)
  WHERE st.closed_at IS NOT NULL AND t.arm NOT IN ('D', 'A')   -- arms D and A: earlier wordings of the ATDD arm, abandoned (PROTOCOL.md 4.7)
  ORDER BY t.repetition, t.arm, st.step)
SELECT json_build_object(
  'rows', coalesce((SELECT json_agg(r) FROM r), '[]'::json),
  'meta', json_build_array(
    json_build_object('label', 'Source', 'value', 'PostgreSQL database of the pilot conductor (tables sf_steps, sf_sessions, sf_measures, sf_probes, sf_incidents)'),
    json_build_object('label', 'Script', 'value', 'tools/no-net/dashboard-data.sh'),
    json_build_object('label', 'Generated', 'value', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'))));
SQL
node -e 'const d=JSON.parse(require("fs").readFileSync(".bench/dashboard/steps.json","utf8"));console.log(d.rows.length+" closed steps")'
psql -d "$db" -AtXc "select (select count(*) from sf_steps where closed_at is not null) || '/' || (select count(*) from sf_probes where status is not null)" > .bench/dashboard/last-signature
# Repetitions run on other machines push their own export to branches no-net-data-2, no-net-data-3 as steps.json.
# Merge them as repetitions 4-6 (machine 2) and 7-9 (machine 3). Only for the pilot database; a branch with no
# export yet is skipped.
if [ "$db" = "sf_pilot" ]; then
  for n in 2 3; do
    rm -f ".bench/dashboard/steps-$n.json"
    if git fetch -q origin "no-net-data-$n" 2>/dev/null; then
      f="$(git ls-tree -r --name-only FETCH_HEAD 2>/dev/null | grep -E '(^|/)steps\.json$' | head -1)"
      [ -n "$f" ] && git show "FETCH_HEAD:$f" > ".bench/dashboard/steps-$n.json" 2>/dev/null
    fi
  done
  node -e '
    const fs = require("fs"); const f = ".bench/dashboard/steps.json"; const d = JSON.parse(fs.readFileSync(f, "utf8"));
    for (const r of d.rows) r.machine = 1;
    let machines = 1; const notes = [];
    for (const n of [2, 3]) {
      let more; try { more = JSON.parse(fs.readFileSync(".bench/dashboard/steps-" + n + ".json", "utf8")).rows; } catch { continue; }
      if (!Array.isArray(more)) continue;
      more = more.filter((r) => r.arm !== "D" && r.arm !== "A");
      for (const r of more) { r.machine = n; r.rep = r.rep + 3 * (n - 1); }
      d.rows = d.rows.concat(more); machines += 1; notes.push("machine " + n + ": " + more.length);
      d.meta.push({ label: "Machine " + n, value: "repetitions " + (3 * n - 2) + " to " + (3 * n) + ", read from branch no-net-data-" + n + " (" + more.length + " closed steps)" });
    }
    for (const r of d.rows) r.planned_trajs = 9 * machines;
    fs.writeFileSync(f, JSON.stringify(d)); console.log("merged: " + d.rows.length + " closed steps; " + (notes.join(", ") || "other machines: nothing yet"));'
fi
