W=$(pwd); cd ${TMPDIR:-/tmp} && rm -rf t && mkdir -p t/ov t/fr t/out && cd t
cat > base.yaml <<'E'
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: 4
logging: "{{fragment:json_logger}}"
E
cat > fr/json_logger.yaml <<'E'
_meta:
  deprecated_reason: "Use structured_logger"
level: INFO
format: json
E
printf 'json_logger:\n  deprecated_reason: "Use structured_logger"\n' > fr/meta.yaml
printf 'training:\n  batch_size: 64\n' > ov/defaults.yaml
echo '{}' > flags.json; echo 'ENV=prod' > env.list
PY="$W/.venv/bin/python $W/synth_configs.py"
R() { rm -f out/*; $PY --base base.yaml --overrides ov --fragments fr --flags flags.json --env env.list --out out; echo "exit $?"; cat out/* 2>/dev/null; }
echo "== ex1"; R; wc -c out/warnings.txt
echo "== ex2"; printf 'experiment_name: ${RUN_NAME}\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n' > base.yaml; echo '# intentionally empty' > env.list; R; ls out
echo "== interp"; printf 'RUN_NAME=r1\nE=\n' > env.list; printf 'experiment_name: ${RUN_NAME}-${RUN_NAME}\ntraining: "{{fragment:a}}"\nresources:\n  profile: standard\n' > base.yaml
printf 'opt: "{{fragment:b}}"\n' > fr/a.yaml; printf 'x: 1\n' > fr/b.yaml; R; wc -c out/warnings.txt
echo "== cycle"; printf 'opt: "{{fragment:a}}"\n' > fr/b.yaml; R
echo "== unknown"; printf 'opt: "{{fragment:zz}}"\n' > fr/b.yaml; R
echo "== badname"; printf 'opt: "{{fragment:Zz}}"\n' > fr/b.yaml; R
echo "== array"; printf -- '- 1\n' > fr/a.yaml; R
echo "== empty"; printf 'experiment_name: ${E}\ntraining: {}\nresources:\n  profile: standard\n' > base.yaml; R
echo "== unknown flag"; $PY --base base.yaml --overrides ov --fragments fr --flags flags.json --env env.list --out out --zz 1; echo "exit $?"
