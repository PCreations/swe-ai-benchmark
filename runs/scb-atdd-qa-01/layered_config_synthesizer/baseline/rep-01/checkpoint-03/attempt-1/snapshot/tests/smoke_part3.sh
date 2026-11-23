W=$(pwd); cd ${TMPDIR:-/tmp} && rm -rf t3 && mkdir -p t3/m/overrides t3/m/flags t3/ov t3/fr && cd t3
PY="$W/.venv/bin/python $W/synth_configs.py"
printf 'experiment_name: ${NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\nlogging: "{{fragment:json_logger}}"\n' > base.yaml
printf 'level: INFO\n' > fr/json_logger.yaml
printf 'json_logger:\n  deprecated_reason: "Use structured_logger"\n' > fr/meta.yaml
printf 'training:\n  batch_size: 64\n' > ov/defaults.yaml
printf 'training:\n  optimizer: sgd\n' > m/overrides/resnet_a.yaml
printf 'training:\n  optimizer: adamw\n' > m/overrides/resnet_b.yaml
echo '{"training":{"optimizer":{"name":"lamb"}, "batch_size":"x"}}' > m/flags/resnet_b.json
echo '{"tag":"g"}' > gflags.json; echo 'NAME=exp' > env.list
cat > m/runs.csv <<'E'
run_id,override_path,flags_path,notes
# comment
resnet_a,overrides/resnet_a.yaml,,baseline

resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,
beta,overrides/beta.yaml,,"x, y"
E
R() { rm -rf out; $PY --manifest m/runs.csv --base base.yaml --overrides ov --fragments fr --flags gflags.json --env env.list --out out; echo "exit $?"; for f in out/summary.json out/warnings.txt out/violations.ndjson; do echo "-- $f"; cat $f; done; ls out/out; }
R
echo "== dup"; echo 'resnet_a,overrides/resnet_a.yaml,,' >> m/runs.csv; R
echo "== allfail"; printf 'run_id,override_path\nbeta,overrides/beta.yaml\n' > m/runs.csv; R
echo "== badhdr"; printf 'run_id,flags_path\nbeta,x\n' > m/runs.csv; R
