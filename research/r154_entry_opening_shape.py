# -*- coding: utf-8 -*-
"""R154: 入场日开盘形态 → 后续收益（用 60min 开盘首小时结构给入场分类）

假设（用户 2026-12-02 提出）: 开盘先急跌/急涨再回拉是洗盘噪声。R153 已证明它对
  止损豁免无效（仅 3/37 是真噪声）。本轮把它用在**入场端**: 入场当天开盘是什么形态,
  是否预测这笔交易的最终收益?

方法:
  每笔 CLOSED 交易 → 成交日 60min 首根(09:30-10:30) → 分类:
    NOISE_SPIKE  冲高>=0.5% 后回落>=0.5% 且收在开盘附近  → "假强"
    NOISE_SWEEP  急跌>=0.5% 后收回>=0.5% 且收在开盘附近  → "假弱"
    GAP_UP       开盘跳空 >= +1%（相对前收）
    GAP_DOWN     开盘跳空 <= -1%
    FLAT         其余
  再按分类统计最终 pnl_pct / 胜率 / PF，检验是否有预测力。

输出: research/handover/_r154_entry_opening_shape.txt / .json
"""
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(r'E:\test\smc_project')
CACHE = ROOT / 'hermes' / 'kline_cache_tencent'
LEDGER = ROOT / 'research' / 'paper_ledger.json'
OUT_TXT = ROOT / 'research' / 'handover' / '_r154_entry_opening_shape.txt'
OUT_JSON = ROOT / 'research' / 'handover' / '_r154_entry_opening_shape.json'
UA = {'User-Agent': 'Mozilla/5.0'}

_m60 = {}


def norm_code(c):
    return str(c or '').strip().split('.')[0].zfill(6)


def load_daily(code):
    c = norm_code(code)
    for suf in ('_SZ', '_SH', '_BJ'):
        p = CACHE / (c + suf + '_daily_800.json')
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding='utf-8'))
            except Exception:
                return []
            if isinstance(raw, dict):
                raw = raw.get('klines') or raw.get('bars') or []
            return [{'t': str(b.get('t'))[:8], 'c': float(b.get('c'))} for b in raw]
    return []


def fetch_m60(code):
    c = norm_code(code)
    if c in _m60:
        return _m60[c]
    p = 'sh' if c.startswith(('6', '9', '5')) else ('bj' if c.startswith(('8', '4')) else 'sz')
    tc = p + c
    url = 'http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m60,,800' % tc
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode('utf-8'))
        arr = (((j.get('data') or {}).get(tc) or {}).get('m60') or [])
    except Exception:
        _m60[c] = []
        return []
    out = []
    for k in arr:
        try:
            out.append({'t': str(k[0]), 'o': float(k[1]), 'c': float(k[2]),
                        'h': float(k[3]), 'l': float(k[4])})
        except Exception:
            continue
    _m60[c] = out
    return out


def classify(daily, code, fill_date):
    """返回 (cls, gap, dip, rec, spike, fade)"""
    bars = fetch_m60(code)
    fb = None
    for b in bars:
        if b['t'][:8] == fill_date and b['t'][8:12] == '1030':
            fb = b
            break
    if not fb:
        return None
    prev_close = None
    for b in daily:
        if b['t'] == fill_date:
            break
        prev_close = b['c']
    o, h, l, c = fb['o'], fb['h'], fb['l'], fb['c']
    if o <= 0:
        return None
    gap = (o / prev_close - 1) * 100 if prev_close else 0.0
    dip = (o - l) / o * 100
    rec = (c - l) / l * 100 if l else 0.0
    spike = (h - o) / o * 100
    fade = (h - c) / h * 100 if h else 0.0
    if spike >= 0.5 and fade >= 0.5 and c <= o * 1.001:
        cls = 'NOISE_SPIKE'
    elif dip >= 0.5 and rec >= 0.5 and c >= o * 0.999:
        cls = 'NOISE_SWEEP'
    elif gap >= 1.0:
        cls = 'GAP_UP'
    elif gap <= -1.0:
        cls = 'GAP_DOWN'
    else:
        cls = 'FLAT'
    return (cls, round(gap, 2), round(dip, 2), round(rec, 2), round(spike, 2), round(fade, 2))


def main():
    d = json.loads(LEDGER.read_text(encoding='utf-8'))
    items = d if isinstance(d, list) else (d.get('orders') or [])
    closed = [t for t in items if isinstance(t, dict) and str(t.get('status')) == 'CLOSED'
              and t.get('pnl_pct') is not None]

    def job(t):
        code = norm_code(t.get('code'))
        fd = str(t.get('filled_at') or '')[:10].replace('-', '')
        if not fd:
            return None
        daily = load_daily(code)
        r = classify(daily, code, fd)
        if not r:
            return None
        return {'code': code, 'fill_date': fd, 'pnl': float(t['pnl_pct']),
                'exit_reason': t.get('exit_reason'), 'cls': r[0],
                'gap': r[1], 'dip': r[2], 'rec': r[3], 'spike': r[4], 'fade': r[5]}

    res = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for r in ex.map(job, closed):
            if r:
                res.append(r)

    def st(rows):
        p = [x['pnl'] for x in rows]
        if not p:
            return 'n=0'
        gp = sum(v for v in p if v > 0)
        gl = -sum(v for v in p if v < 0)
        wr = sum(1 for v in p if v > 0) / len(p) * 100
        return 'n=%3d avg=%+6.2f%% wr=%5.1f%% pf=%5.2f' % (
            len(p), sum(p) / len(p), wr, (gp / gl if gl > 0 else 99))

    from collections import Counter
    lines = ['=== R154 入场日开盘形态 → 最终收益 %s ===' % time.strftime('%Y-%m-%d %H:%M:%S'),
             '样本: %d 笔（有 60min 开盘首小时数据）' % len(res), '']
    lines.append('【按入场日开盘形态分组】')
    order = ['NOISE_SWEEP', 'NOISE_SPIKE', 'GAP_UP', 'GAP_DOWN', 'FLAT']
    for k in order:
        rows = [x for x in res if x['cls'] == k]
        lines.append('  %-12s %s' % (k, st(rows)))
    lines.append('')
    lines.append('【按开盘跳空强度分组】')
    for lo, hi, lab in ((-99, -3, 'gap <= -3%'), (-3, -1, '-3% < gap <= -1%'),
                        (-1, 1, '|gap| < 1%'), (1, 3, '1% <= gap < 3%'), (3, 99, 'gap >= 3%')):
        rows = [x for x in res if lo <= x['gap'] < hi]
        lines.append('  %-16s %s' % (lab, st(rows)))
    lines.append('')
    lines.append('【按开盘首小时最大冲高幅度】')
    for lo, hi, lab in ((0, 0.5, 'spike < 0.5%'), (0.5, 1.5, '0.5-1.5%'),
                        (1.5, 3, '1.5-3%'), (3, 999, 'spike >= 3%')):
        rows = [x for x in res if lo <= x['spike'] < hi]
        lines.append('  %-16s %s' % (lab, st(rows)))
    lines.append('')
    lines.append('【按出场原因 × 是否开盘冲高】')
    for reason in ('SL_HIT', 'TIME_STOP'):
        sp = [x for x in res if x['exit_reason'] == reason and x['spike'] >= 1.0]
        ns = [x for x in res if x['exit_reason'] == reason and x['spike'] < 1.0]
        lines.append('  %-10s 冲高>=1%%: %s | 冲高<1%%: %s' % (reason, st(sp), st(ns)))

    txt = '\n'.join(lines)
    OUT_TXT.parent.mkdir(parents=True, exist_ok=True)
    OUT_TXT.write_text(txt + '\n', encoding='utf-8')
    json.dump(res, open(OUT_JSON, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(txt)


if __name__ == '__main__':
    main()
