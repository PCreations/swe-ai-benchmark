"""QA-like cases on data with contiguous partitions: python tests/run_qa_sorted.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_qa as Q
RS = Q.RS
_g = RS.gen
RS.gen = lambda n, rnd, t: sorted(_g(n, rnd, t), key=lambda r: (r['user'], r['day']))
for i, r in enumerate(RS.gen(0, None, False) or []):
    pass


def ex3(rows, t):
    out = [None] * len(rows)
    for k, ids in Q.parts(rows, lambda r: (r['user'], r['day'])).items():
        for p, i in enumerate(ids):
            v = rows[i]['value']
            out[i] = {'user': rows[i]['user'], 'day': rows[i]['day'], 'value': v, 'row_number': p + 1,
                      'day_rank': 1 + sum(1 for j in ids if rows[j]['value'] > v)}
    return out


def gmed3(rows, t):
    out = []
    h = {}
    for r in rows:
        l = h.setdefault(r['user'], [])
        l.append(r['value'])
        out.append({'user': r['user'], 'value': r['value'], 'median3': Q.med(l[-3:])})
    return out


EX3 = [{'user': u, 'day': d, 'value': v} for u, d, v in
       [('u1', 'd1', 10), ('u1', 'd1', 50), ('u1', 'd1', 30), ('u2', 'd1', 5), ('u2', 'd1', 15)]]
EX2 = [{'user': u, 'value': v} for u, v in [('u1', 10), ('u1', 20), ('u1', 100), ('u2', 5), ('u2', 15), ('u2', 25)]]
DS3 = [{'user': u, 'value': v} for u, v in [('u1', 100), ('u1', 75), ('u1', 75), ('u1', 50), ('u2', 30), ('u2', 30), ('u2', 10)]]
DS4 = [{'user': u, 'value': v} for u, v in [('u1', 50), ('u1', 75), ('u1', 75), ('u1', 100), ('u2', 30), ('u2', 10), ('u2', 30)]]
RS.CASES = {
    'dense_desc': (Q.dense_full(True), Q.DS, ('csv',)),
    'dense_asc': (Q.dense_full(False), Q.DS, ('csv',)),
    'dense_sorted_desc': (Q.dense_full(True), DS3, ('csv', 'jsonl')),
    'dense4_desc': (Q.dense_full(True), DS4, ('csv',)),
    'dense4_asc': (Q.dense_full(False), DS4, ('tsv',)),
    'ex3': (ex3, EX3, ('tsv',)),
    'ex2': (gmed3, EX2, ('csv',)),
}
if __name__ == '__main__':
    RS.main()
