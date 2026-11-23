M="../../.venv/bin/python ../../mtl.py"
t(){ desc=$1; shift; out=$($M "$@" 2>&1 >/dev/null); echo "$desc -> $? $out"; }
t nojoin --dsl e_nojoin.dsl --ingest-config cfg.yaml
t dup --dsl e_dup.dsl --ingest-config cfg.yaml
t ts --dsl e_ts.dsl --ingest-config cfg.yaml
t type --dsl e_type.dsl --ingest-config cfg.yaml
t okcast --dsl ok_cast.dsl --ingest-config cfg.yaml
t jt --dsl e_jt.dsl --ingest-config cfg.yaml
t post --dsl e_post.dsl --ingest-config cfg.yaml
t src --dsl e_src.dsl --ingest-config cfg.yaml
t amb --dsl e_amb.dsl --ingest-config cfg.yaml
t noproj --dsl e_noproj.dsl --ingest-config cfg.yaml
t grp --dsl e_grp.dsl --ingest-config cfg.yaml
t nocfg --dsl j.dsl --input data/pos
t cfgmissing --dsl j.dsl --ingest-config nope.yaml
t cfgdir --dsl j.dsl --ingest-config data
t tie --dsl j.dsl --ingest-config c_tie.yaml
t schema --dsl j.dsl --ingest-config c_schema.yaml
t cast --dsl j.dsl --ingest-config c_cast.yaml
t malformed --dsl j.dsl --ingest-config c_bad.yaml
t badjson --dsl j.dsl --ingest-config c_bad.json
t strict --dsl j.dsl --ingest-config cfg.yaml --strict
