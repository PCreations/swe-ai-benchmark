"""Debug helper: python tests/show_spec.py <case> <fmt>  -> prints inferred spec features/columns."""
import json, os, random, sys, subprocess, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_windows as W
RS = W.RS
name, fmt = sys.argv[1], sys.argv[2]
ref, sample, _ = RS.CASES[name]
t = fmt in ('csv', 'tsv')
srows = RS.gen(sample, random.Random(7), t)
sout = ref(srows, t)
conv = (lambda rs: [{k: RS.S(v, True) for k, v in r.items()} for r in rs]) if t else (lambda rs: rs)
d = tempfile.mkdtemp(dir=os.environ.get('TMPDIR'))
RS.write(os.path.join(d, 'input.' + fmt), fmt, conv(srows), list(srows[0].keys()))
RS.write(os.path.join(d, 'output.' + fmt), fmt, conv(sout), list(sout[0].keys()))
p = subprocess.run([sys.executable, RS.GEN, 'mm', '--output', d + '/o', '--sample', d, '--python'], capture_output=True, text=True)
print(p.stderr)
sys.path.insert(0, d + '/o')
import mm
print(json.dumps(mm.SPEC.get('features'), indent=None))
print(json.dumps([c for c in mm.SPEC['columns'] if c['op'] not in ('copy',)]))
