"""QA-like small-sample cases: python tests/run_qa.py [filter]"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_windows as W  # noqa
RS = W.RS
parts, med = W.parts, W.med


def dense_full(desc):
    def ref(rows, t):
        out = [None] * len(rows)
        for k, ids in parts(rows, lambda r: r['user']).items():
            for i in ids:
                v = rows[i]['value']
                out[i] = {'user': rows[i]['user'], 'value': v,
                          'dense_rank': 1 + len(set(rows[j]['value'] for j in ids
                                                    if (rows[j]['value'] > v if desc else rows[j]['value'] < v)))}
        return out
    return ref


def dense_run(desc):
    def ref(rows, t):
        out = []
        seen = {}
        for r in rows:
            s = seen.setdefault(r['user'], set())
            s.add(r['value'])
            v = r['value']
            out.append({'user': r['user'], 'value': v,
                        'dense_rank': 1 + len([x for x in s if (x > v if desc else x < v)])})
        return out
    return ref


def g_avg3(rows, t):
    out = []
    h = {}
    for r in rows:
        l = h.setdefault(r['user'], [])
        l.append(r['value'])
        w = l[-3:]
        out.append({'user': r['user'], 'value': r['value'], 'avg3': sum(w) / len(w)})
    return out


def seg_run(total):
    def ref(rows, t):
        segs = []
        last = {}
        for i, r in enumerate(rows):
            s = r['session']
            segs.append(1 if s not in last else segs[last[s]] + (1 if r['t'] - rows[last[s]]['t'] >= 5 else 0))
            last[s] = i
        out = [None] * len(rows)
        for k, ids in parts(list(range(len(rows))), lambda i: (rows[i]['session'], segs[i])).items():
            c = 0
            for i in ids:
                c += rows[i]['value']
                out[i] = {'session': rows[i]['session'], 't': rows[i]['t'], 'value': rows[i]['value'],
                          'segment_id': segs[i],
                          'seg_sum': sum(rows[j]['value'] for j in ids) if total else c}
        return out
    return ref


def bands(rows, t):
    return [{'i': r['i'], 'value': r['value'], 'band': 'low' if r['value'] < 20 else ('mid' if r['value'] < 40 else 'high')} for r in rows]


def bands2(rows, t):
    return [{'i': r['i'], 'value': r['value'], 'band': 'low' if r['value'] < 30 else 'high'} for r in rows]


def hyst(rows, t):
    out = []
    st = 'low'
    for r in rows:
        if r['value'] >= 50:
            st = 'high'
        elif r['value'] <= 10:
            st = 'low'
        out.append({'i': r['i'], 'value': r['value'], 'band': st})
    return out


def U(spec):
    return [{'i': i + 1, 'user': u, 'value': v} for i, (u, v) in enumerate(spec)]


DS = U([('u1', 50), ('u1', 75), ('u1', 75), ('u1', 100), ('u2', 30), ('u2', 10), ('u2', 30), ('u2', 20)])
DS2 = U([('u1', 50), ('u2', 30), ('u1', 75), ('u1', 75), ('u2', 10), ('u1', 100), ('u2', 30), ('u1', 20)])
AV = U([('u1', 10), ('u1', 20), ('u1', 30), ('u1', 40), ('u2', 5), ('u2', 15), ('u2', 25), ('u2', 35)])
AV2 = U([('u1', 10), ('u1', 20), ('u1', 30), ('u2', 5), ('u2', 15), ('u2', 25)])
SG = [{'session': s, 't': t, 'value': v} for s, t, v in
      [('s1', 1, 100), ('s1', 3, 200), ('s1', 10, 50), ('s1', 12, 20), ('s2', 1, 5), ('s2', 4, 15), ('s2', 20, 7)]]
BD = [{'i': i + 1, 'value': v} for i, v in enumerate([15, 45, 90, 5, 25, 33, 60, 12, 41, 19])]

RS.CASES = {
    'dense_desc': (dense_full(True), DS, ('csv',)),
    'dense_asc': (dense_full(False), DS, ('csv',)),
    'dense_desc2': (dense_full(True), DS2, ('jsonl',)),
    'dense_run_asc': (dense_run(False), DS2, ('csv',)),
    'gavg3': (g_avg3, AV, ('csv',)),
    'gavg3b': (g_avg3, AV2, ('jsonl',)),
    'seg_cum': (seg_run(False), SG, ('json', 'csv')),
    'seg_tot': (seg_run(True), SG, ('json',)),
    'bands': (bands, BD, ('csv', 'json')),
    'bands2': (bands2, BD, ('csv',)),
    'hyst': (hyst, BD, ('csv',)),
}


def trend(rows, t):
    out = []
    st = 'flat'
    for i, r in enumerate(rows):
        if i and r['value'] > rows[i - 1]['value']:
            st = 'up'
        elif i and r['value'] < rows[i - 1]['value']:
            st = 'down'
        out.append({'i': r['i'], 'value': r['value'], 'band': st})
    return out


RS.CASES['trend'] = (trend, [{'i': i + 1, 'value': v} for i, v in enumerate([15, 45, 90, 30, 30, 60, 20, 5, 41, 19, 19, 50])], ('csv', 'jsonl'))
if __name__ == '__main__':
    RS.main()
