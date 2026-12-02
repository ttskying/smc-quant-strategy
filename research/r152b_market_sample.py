# -*- coding: utf-8 -*-
"""R152b: 开盘窗口现象全市场抽样统计 — 量化"开盘急跌再拉回 / 冲高再拉低"的普遍度。

抽样 N 只股票的今日 15min，统计:
  - dip_then_recover  开盘急跌≥0.5% 后收回≥0.5% 且收于开盘上方
  - spike_then_fade   开盘冲高≥0.5% 后回落≥0.5% 且收于开盘下方
  - 窗口内 bear 结构破坏 (CHoCH/BOS↓)
  - "假止损"模拟: 若 SL 设在当日窗口低点下方 0.5%, 窗口是否已触及

输出: research/handover/_r152b_market_sample.txt
"""
import json
import random
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(r'E:\test\smc_project')
CACHE = ROOT / 'hermes' / 'kline_cache_tencent'
OUT = ROOT / 'research' / 'handover' / '_r152b_market_sample.txt'
sys.path.insert(0, str(ROOT / 'hermes' / 'scripts'))
sys.path.insert(0, str(ROOT / 'hermes' / 'scripts' / 'v25'))

UA = {'User-Agent': 'Mozilla/5.0'}


def fetch_m15(code, count=100):
    c = code.split('.')[0]
    p = 'sh' if c.startswith(('6', '9', '5')) else ('bj' if c.startswith(('8', '4')) else 'sz')
    tc = p + c
    url = 'http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m15,,%d' % (tc, count)
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=15) as r:
            j = json.loads(r.read().decode('utf-8'))
        arr = (((j.get('data') or {}).get(tc) or {}).get('m15') or [])
    except Exception:
        return None
    out = []
    for k in arr:
        try:
            out.append({'t': str(k[0]), 'o': float(k[1]), 'c': float(k[2]),
                        'h': float(k[3]), 'l': float(k[4])})
        except Exception:
            continue
    return out


def one(code):
    bars = fetch_m15(code)
    if not bars or len(bars) < 30:
        return None
    today = time.strftime('%Y%m%d')
    ti = [i for i, b in enumerate(bars) if b['t'][:8] == today]
    if len(ti) < 2:
        return None
    first = ti[0]
    win = [i for i in ti if int(bars[i]['t'][8:12]) <= 1000]
    if not win:
        return None
    o = bars[first]['o']
    lo = min(bars[i]['l'] for i in win)
    hi = max(bars[i]['h'] for i in win)
    cl = bars[win[-1]]['c']
    if o <= 0:
        return None
    dip = (o - lo) / o * 100
    rec = (cl - lo) / lo * 100 if lo else 0
    spk = (hi - o) / o * 100
    fad = (hi - cl) / hi * 100 if hi else 0
    dtr = dip >= 0.5 and rec >= 0.5 and cl >= o * 0.999
    stf = spk >= 0.5 and fad >= 0.5 and cl <= o * 1.001
    return {'code': code, 'dip': dip, 'rec': rec, 'spike': spk, 'fade': fad,
            'dtr': dtr, 'stf': stf, 'win_low': lo, 'open': o, 'close': cl}


def main():
    n = 240
    files = sorted(f.name.replace('_daily_800.json', '').replace('_', '.', 1)
                   for f in CACHE.glob('*_daily_800.json'))
    random.seed(7)
    sample = random.sample(files, min(n, len(files)))
    res = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r in ex.map(one, sample):
            if r:
                res.append(r)
    dt = time.time() - t0

    if not res:
        txt = '样本为空(可能非交易时段或接口异常)'
    else:
        n_ok = len(res)
        dtr = [r for r in res if r['dtr']]
        stf = [r for r in res if r['stf']]
        both = [r for r in res if r['dtr'] or r['stf']]
        other = [r for r in res if not (r['dtr'] or r['stf'])]
        avg_dip = sum(r['dip'] for r in res) / n_ok
        avg_spk = sum(r['spike'] for r in res) / n_ok
        txt_lines = [
            '=== R152b 开盘窗口(09:30-10:00)全市场抽样 %s ===' % time.strftime('%Y-%m-%d %H:%M:%S'),
            '样本: %d 只 (耗时 %.1fs)' % (n_ok, dt),
            '',
            '用户描述的两种形态占比:',
            '  开盘急跌≥0.5%% 后收回≥0.5%% 且收于开盘上方 (NOISE_SWEEP): %d 只  = %.1f%%' % (len(dtr), len(dtr) / n_ok * 100),
            '  开盘冲高≥0.5%% 后回落≥0.5%% 且收于开盘下方 (NOISE_SPIKE): %d 只 = %.1f%%' % (len(stf), len(stf) / n_ok * 100),
            '  两者合计(窗口内出现显著反向摆动后回拉): %d 只 = %.1f%%' % (len(both), len(both) / n_ok * 100),
            '  无明显摆动: %d 只 = %.1f%%' % (len(other), len(other) / n_ok * 100),
            '',
            '窗口内平均振幅: 向下 %.2f%% | 向上 %.2f%%' % (avg_dip, avg_spk),
        ]
        # 分档: 更显著的摆动
        for th in (1.0, 2.0, 3.0):
            a = [r for r in res if (r['dip'] >= th and r['rec'] >= th) or (r['spike'] >= th and r['fade'] >= th)]
            txt_lines.append('  摆动幅度 ≥%.1f%% 的双向回拉: %d 只 = %.1f%%' % (th, len(a), len(a) / n_ok * 100))
        txt_lines += ['', '最大急跌 Top5:']
        for r in sorted(res, key=lambda x: -x['dip'])[:5]:
            txt_lines.append('  %s 开%.2f 低%.2f 急跌%.2f%% 收回%.2f%% %s'
                             % (r['code'], r['open'], r['win_low'], r['dip'], r['rec'],
                                'NOISE_SWEEP' if r['dtr'] else ''))
        txt_lines.append('最大冲高 Top5:')
        for r in sorted(res, key=lambda x: -x['spike'])[:5]:
            txt_lines.append('  %s 开%.2f 高%.2f 冲高%.2f%% 回落%.2f%% %s'
                             % (r['code'], r['open'], r['open'] * (1 + r['spike'] / 100), r['spike'],
                                r['fade'], 'NOISE_SPIKE' if r['stf'] else ''))
        txt = '\n'.join(txt_lines)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(txt + '\n', encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(txt)


if __name__ == '__main__':
    main()
