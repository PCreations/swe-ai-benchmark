#!/bin/sh
# Smoke tests for synth_configs.py; run from the workspace root.
P=$(pwd)
PY="$P/.venv/bin/python $P/synth_configs.py"
T="$P/tests/tmp"
rm -rf "$T" && mkdir -p "$T/fr" "$T/ov" "$T/out" "$T/out2" && cd "$T" || exit 1; touch env.list
cat > base.yaml <<'E'
experiment_name: qp-trials
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 4
E
printf 'training:\n  batch_size: 32\nresources:\n  profile: standard\n  world_size: 1\n' > ov/defaults.yaml
printf 'training:\n  batch_size: 64\nresources:\n  world_size: 8\n' > ov/run.yaml
echo '{"training": {"optimizer": "adamw"}, "resources": {"accelerators": "x"}}' > flags.json
echo "== conflict"; $PY --out out --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list; echo "exit $?"; cat out/*
echo '{"training": {"optimizer": "adamw"}}' > flags.json
rm -f out/*
echo "== example 1"; $PY --out out --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list; echo "exit $?"; cat out/*; wc -c out/warnings.txt
printf 'training:\n  optimizer: adam\n' > base.yaml; printf 'resources:\n  profile: standard\n' > ov/defaults.yaml; rm ov/run.yaml flags.json
echo "== example 2"; $PY --out out2 --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list; echo "exit $?"; ls out2
printf 'a: 1\na: 2\n' > base.yaml
echo "== unknown flag"; $PY --out out2 --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list --x 1
echo "== dup key"; $PY --out out2 --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list
printf 'x: &a {experiment_name: e}\n<<: *a\ntraining: {}\nd: 2020-01-01\n' > base.yaml
echo "== anchors"; $PY --out out2 --base base.yaml --overrides ov --flags flags.json --fragments fr --env env.list; cat out2/*
echo "== missing base"; $PY --out out2 --base nope.yaml --overrides ov --flags flags.json --fragments fr --env env.list
