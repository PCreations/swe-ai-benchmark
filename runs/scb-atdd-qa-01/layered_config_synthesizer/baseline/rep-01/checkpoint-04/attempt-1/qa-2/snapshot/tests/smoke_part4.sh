W=$(pwd); cd ${TMPDIR:-/tmp} && rm -rf t4 && mkdir -p t4/m/overrides t4/ov t4/fr && cd t4
PY="$W/.venv/bin/python $W/synth_configs.py"
printf 'experiment_name: exp\ntraining:\n  optimizer: adam\nresources:\n  profile: ${PROF}\n' > base.yaml
printf 'training:\n  batch_size: 64\n' > ov/defaults.yaml
cat > hardware.yaml <<'E'
gpu_xlarge:
  accelerators: [{type: a100, count: 8}]
  max_world_size: 32
  defaults:
    resources: {world_size: 16}
    training: {launcher: torchrun}
  constraints:
    world_size_multiple_of: 8
small:
  accelerators: [{type: t4, count: 1}]
  max_world_size: 4
E
cat > schema.json <<'E'
{"type":"object","required":["training"],"properties":{"training":{"type":"object","required":["optimizer"],"properties":{"optimizer":{"type":"string"},"batch_size":{"type":"integer","minimum":1}}}}}
E
printf 'resources:\n  world_size: 12\n' > m/overrides/alpha.yaml
printf 'training:\n  optimizer: null\n  batch_size: 0\n' > m/overrides/beta.yaml
printf 'resources:\n  profile: nope\n' > m/overrides/gamma.yaml
printf 'resources:\n  profile: small\n  world_size: 8\n' > m/overrides/delta.yaml
printf '{}' > m/overrides/eps.yaml
echo '{}' > gflags.json; echo 'PROF=gpu_xlarge' > env.list
printf 'run_id,override_path,flags_path,notes\neps,overrides/eps.yaml,,\nalpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\ngamma,overrides/gamma.yaml,,\ndelta,overrides/delta.yaml,,\n' > m/runs.csv
R() { rm -rf out; $PY --base base.yaml --overrides ov --fragments fr --manifest m/runs.csv --flags gflags.json --schema schema.json --hardware hardware.yaml --env env.list --out out; echo "exit $?"; for f in out/summary.json out/warnings.txt out/violations.ndjson; do echo "-- $f"; cat $f; done; ls out/out; cat out/out/*.json; }
R
echo "== missing schema"; mv schema.json s.bak; R; mv s.bak schema.json
