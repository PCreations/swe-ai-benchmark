"""Embed dev/ runtime templates into dynamic_buffer.py (between markers)."""
import re, sys
p = 'dynamic_buffer.py'
s = open(p).read()
parts = {'RUNTIME_CPP_H': 'dev/hdr.h', 'RUNTIME_CPP': 'dev/rt.cpp', 'RUNTIME_RS': 'dev/lib.rs'}
block = '# >>> embedded native runtimes\n'
import os
for name, f in parts.items():
    if not os.path.exists(f):
        continue
    c = open(f).read()
    assert "'''" not in c
    block += "%s = r'''%s'''\n\n" % (name, c)
block += '# <<< embedded native runtimes\n'
if '# >>> embedded native runtimes' in s:
    s = re.sub(r'# >>> embedded native runtimes\n.*?# <<< embedded native runtimes\n', lambda m: block, s, flags=re.S)
else:
    s = s.replace('\ndef gen_python(', '\n' + block + '\n\ndef gen_python(', 1)
open(p, 'w').write(s)
