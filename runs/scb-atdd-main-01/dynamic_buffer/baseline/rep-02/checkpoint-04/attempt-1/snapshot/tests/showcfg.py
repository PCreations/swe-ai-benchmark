import sys, json, re
for s in sys.argv[1:]:
    src=open('tests/gen/dyna_%s/__init__.py'%s).read()
    m=re.search(r'CONFIG = json.loads\((.*)\)\n',src); c=json.loads(json.loads(m.group(1)))
    print(s, 'filter', json.dumps(c['filter']), 'nb', json.dumps(c.get('neighbor')))
    for n,sp in c['columns']:
        if sp['kind']=='state': print('   ', n, json.dumps(sp))
