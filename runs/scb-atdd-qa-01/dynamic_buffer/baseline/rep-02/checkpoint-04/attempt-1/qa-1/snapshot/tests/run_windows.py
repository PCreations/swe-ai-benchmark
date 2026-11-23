"""Part 4 window/partition tests: python tests/run_windows.py [filter]  (reuses run_stateful's driver)."""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_stateful as RS  # noqa: E402


def gen(n, rnd, textual):
    rows = []
    sess = 1
    t = 0
    for i in range(n):
        if i and rnd.random() < 0.12:
            sess += 1
        t += rnd.choice([1, 1, 2, 3, 7, 1, 2, 9]) if rnd.random() < 0.9 else 1
        rows.append({'i': i + 1, 'user': rnd.choice(['u1', 'u2', 'u3', 'u4']), 'session': 's%d' % sess,
                     'day': rnd.choice(['d1', 'd2']), 't': t, 'value': rnd.randint(0, 60),
                     'status': rnd.choice(['ok', 'ok', 'ok', 'start'])})
    return rows


def med(xs):
    return sorted(xs)[(len(xs) - 1) // 2]


def parts(rows, key):
    idx = {}
    for i, r in enumerate(rows):
        idx.setdefault(key(r), []).append(i)
    return idx


def centered(col, L, R, f, key=None, name='w', nd=None):
    def ref(rows, t):
        out = [None] * len(rows)
        for k, ids in parts(rows, key or (lambda r: 0)).items():
            for p, i in enumerate(ids):
                w = [rows[j][col] for j in ids[max(0, p - L):p + R + 1]]
                v = f(w, rows[i][col])
                out[i] = {'i': rows[i]['i'], 'user': rows[i]['user'], col: rows[i][col],
                          name: round(v, nd) if nd is not None else v}
        return out
    return ref


def mean(w, c=None):
    return sum(w) / len(w)


def rank_desc(w, c):
    return 1 + sum(1 for x in w if x > c)


def ref_user_rn(rows, t):
    cnt = {}
    out = []
    for r in rows:
        cnt[r['user']] = cnt.get(r['user'], 0) + 1
        out.append({'i': r['i'], 'user': r['user'], 'rn': cnt[r['user']]})
    return out


def ref_sess_rank2(rows, t):
    out = [None] * len(rows)
    for k, ids in parts(rows, lambda r: r['session']).items():
        for p, i in enumerate(ids):
            v = rows[i]['value']
            out[i] = {'session': rows[i]['session'], 'value': v, 'row_number': p + 1,
                      'rank': 1 + sum(1 for j in ids if rows[j]['value'] > v),
                      'from_end': len(ids) - p}
    return out


def ref_dense(rows, t):
    out = [None] * len(rows)
    for k, ids in parts(rows, lambda r: (r['user'], r['day'])).items():
        for p, i in enumerate(ids):
            v = rows[i]['value']
            out[i] = {'user': rows[i]['user'], 'day': rows[i]['day'], 'value': v,
                      'drank': 1 + len(set(rows[j]['value'] for j in ids if rows[j]['value'] < v))}
    return out


def ref_user_seg(rows, t):
    last = {}
    seg = {}
    cum = {}
    out = []
    for r in rows:
        u = r['user']
        if u not in last:
            seg[u] = 1
        elif r['t'] - last[u] >= 10:
            seg[u] += 1
        last[u] = r['t']
        k = (u, seg[u])
        cum[k] = cum.get(k, 0) + r['value']
        out.append({'i': r['i'], 'user': u, 't': r['t'], 'value': r['value'], 'seg': seg[u], 'seg_sum': cum[k]})
    return out


def ref_sess_seg_avg(rows, t):
    out = [None] * len(rows)
    segs = []
    last = {}
    for i, r in enumerate(rows):
        s = r['session']
        if s not in last:
            segs.append(1)
        else:
            segs.append(segs[last[s]] + (1 if r['t'] - rows[last[s]]['t'] >= 5 else 0))
        last[s] = i
    for k, ids in parts(rows, lambda r: r['session']).items():
        pass
    groups = parts(list(range(len(rows))), lambda i: (rows[i]['session'], segs[i]))
    for k, ids in groups.items():
        m = sum(rows[j]['value'] for j in ids) / len(ids)
        for i in ids:
            out[i] = {'session': rows[i]['session'], 't': rows[i]['t'], 'value': rows[i]['value'],
                      'segment_id': segs[i], 'seg_avg': round(m, 2)}
    return out


def ref_since_start(rows, t):
    out = []
    c = 0
    for r in rows:
        c = 0 if r['status'] == 'start' else c + 1
        out.append({'i': r['i'], 'status': r['status'], 'since': c})
    return out


def ref_seg_med5(rows, t):
    out = []
    seg = 1
    hist = []
    for i, r in enumerate(rows):
        if i and r['t'] - rows[i - 1]['t'] >= 7:
            seg += 1
            hist = []
        hist.append(r['value'])
        out.append({'i': r['i'], 't': r['t'], 'value': r['value'], 'segment': seg, 'med5': med(hist[-5:]),
                    'pos': len(hist)})
    return out


RS.gen = gen
RS.CASES = {
    'cmed3': (centered('value', 1, 1, lambda w, c: med(w), name='med3'), 40, ('jsonl', 'csv')),
    'look_med3': (centered('value', 0, 2, lambda w, c: med(w), name='med3'), 40, ('json',)),
    'cavg5': (centered('value', 2, 2, mean, name='avg5', nd=2), 40, ('csv', 'jsonl')),
    'user_med3': (centered('value', 2, 0, lambda w, c: med(w), key=lambda r: r['user'], name='m3'), 40, ('csv', 'json')),
    'user_cavg': (centered('value', 1, 1, mean, key=lambda r: r['user'], name='ca', nd=3), 40, ('jsonl', 'tsv')),
    'user_c17': (centered('value', 8, 8, lambda w, c: med(w), key=lambda r: r['user'], name='m17'), 60, ('jsonl',)),
    'win_rank': (centered('value', 2, 2, rank_desc, name='wrank'), 40, ('csv',)),
    'user_rn': (ref_user_rn, 40, ('csv', 'jsonl')),
    'sess_rank': (ref_sess_rank2, 40, ('jsonl', 'csv')),
    'dense': (ref_dense, 40, ('json', 'tsv')),
    'user_seg': (ref_user_seg, 50, ('csv', 'jsonl')),
    'seg_avg': (ref_sess_seg_avg, 50, ('json', 'csv')),
    'since_start': (ref_since_start, 40, ('csv', 'jsonl')),
    'seg_med5': (ref_seg_med5, 50, ('jsonl', 'csv')),
}


def ref_user_rank(rows, t):
    out = [None] * len(rows)
    for k, ids in parts(rows, lambda r: r['user']).items():
        for p, i in enumerate(ids):
            v = rows[i]['value']
            out[i] = {'i': rows[i]['i'], 'user': rows[i]['user'], 'value': v,
                      'urank': 1 + sum(1 for j in ids if rows[j]['value'] < v), 'left': len(ids) - p - 1}
    return out


def ref_useg_end(rows, t):
    segs = []
    last = {}
    for i, r in enumerate(rows):
        u = r['user']
        if u not in last:
            segs.append(1)
        else:
            segs.append(segs[last[u]] + (1 if r['t'] - rows[last[u]]['t'] >= 10 else 0))
        last[u] = i
    out = [None] * len(rows)
    for k, ids in parts(list(range(len(rows))), lambda i: (rows[i]['user'], segs[i])).items():
        for p, i in enumerate(ids):
            out[i] = {'i': rows[i]['i'], 'user': rows[i]['user'], 't': rows[i]['t'], 'useg': segs[i],
                      'to_end': len(ids) - p, 'seg_med': med([rows[j]['value'] for j in ids])}
    return out


def ref_filter_rn(rows, t):
    cnt = {}
    out = []
    for r in rows:
        if r['status'] == 'start':
            continue
        k = (r['user'], r['day'])
        cnt[k] = cnt.get(k, 0) + 1
        out.append({'i': r['i'], 'user': r['user'], 'day': r['day'], 'n': cnt[k]})
    return out


RS.CASES.update({
    'user_rank': (ref_user_rank, 50, ('csv', 'jsonl')),
    'useg_end': (ref_useg_end, 60, ('jsonl', 'csv')),
    'pair_cavg': (centered('value', 1, 2, mean, key=lambda r: (r['user'], r['day']), name='pc', nd=2), 60, ('jsonl', 'csv')),
    'filter_rn': (ref_filter_rn, 50, ('csv', 'json')),
})

if __name__ == '__main__':
    RS.main()
