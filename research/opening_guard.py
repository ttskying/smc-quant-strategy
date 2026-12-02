# -*- coding: utf-8 -*-
"""opening_guard.py — 开盘窗口结构守卫（影子模式, 记录-only）

问题（用户 2026-12-02）:
  A 股开盘 30 分钟内大量标的先急跌/急涨再回拉（全市场抽样 29.6%）。当前 try_exit 用
  **当日累计 low/high**「盘中触过即算」判 SL/TP —— 开盘那根影线一旦印出，当天永远算
  触发，会被洗盘噪声扫掉。

方法（用户指示: 用我们的小周期结构与 SMC 策略）:
  取 15min bars, 用同一套 smc_core_pine_like 引擎判开盘窗口内的结构性质:
    - NOISE_SWEEP : 急跌≥0.5% 后收回, 且未出现 bear CHoCH/BOS 确认 → 扫损/洗盘
    - NOISE_SPIKE : 冲高≥0.5% 后回落, 且未出现结构确认 → 冲高诱多
    - STRUCT_BREAK: 窗口内出现 CHOCH↓/BOS↓ 确认 → 结构真破坏
    - NO_EVENT    : 无明显摆动

影子语义: 只在 SL 即将触发时, 记录「策略上本应持有(噪声) / 本应止损(真破坏)」,
**不修改任何成交/持仓状态**。观察样本足够后再由用户批准是否升级为强制。

对外:
  verdict(code) -> dict | None        带 5 分钟缓存的判别结果
  shadow_log(code, rec) -> None      追加写 research/handover/opening_guard_shadow.jsonl
"""
import json
import time
import urllib.request
from pathlib import Path

ROOT = Path(r'E:\test\smc_project')
SHADOW_LOG = ROOT / 'research' / 'handover' / 'opening_guard_shadow.jsonl'
UA = {'User-Agent': 'Mozilla/5.0'}

_CACHE = {}          # code -> (ts, verdict)
_CACHE_TTL = 300     # 5 分钟
FAIL_TTL = 60


def norm_code(code):
    c = str(code or '').strip().split('.')[0]
    return c.zfill(6)


def _fetch_m15(code, count=120):
    c = norm_code(code)
    p = 'sh' if c.startswith(('6', '9', '5')) else ('bj' if c.startswith(('8', '4')) else 'sz')
    tc = p + c
    url = 'http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m15,,%d' % (tc, count)
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=12) as r:
            j = json.loads(r.read().decode('utf-8'))
        arr = (((j.get('data') or {}).get(tc) or {}).get('m15') or [])
    except Exception as e:
        return None, str(e)[:80]
    out = []
    for k in arr:
        try:
            out.append({'t': str(k[0]), 'o': float(k[1]), 'c': float(k[2]),
                        'h': float(k[3]), 'l': float(k[4])})
        except Exception:
            continue
    return out, None


def verdict(code, window='1000'):
    """返回 {verdict, dip_pct, rec_pct, spike_pct, fall_pct, struct_break, ...} 或 None"""
    c = norm_code(code)
    now = time.time()
    hit = _CACHE.get(c)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]

    bars, err = _fetch_m15(c)
    if not bars or len(bars) < 30:
        _CACHE[c] = (now - _CACHE_TTL + FAIL_TTL, None)
        return None

    today = time.strftime('%Y%m%d')
    ti = [i for i, b in enumerate(bars) if b['t'][:8] == today]
    if len(ti) < 2:
        _CACHE[c] = (now, None)
        return None
    first = ti[0]
    win = [i for i in ti if int(bars[i]['t'][8:12]) <= int(window)] or [first]
    o = bars[first]['o']
    if o <= 0:
        _CACHE[c] = (now, None)
        return None
    lo = min(bars[i]['l'] for i in win)
    hi = max(bars[i]['h'] for i in win)
    cl = bars[win[-1]]['c']
    dip = (o - lo) / o * 100
    rec = (cl - lo) / lo * 100 if lo else 0.0
    spk = (hi - o) / o * 100
    fad = (hi - cl) / hi * 100 if hi else 0.0

    struct_break = 0
    try:
        import sys
        v25 = str(ROOT / 'hermes' / 'scripts' / 'v25')
        if v25 not in sys.path:
            sys.path.insert(0, v25)
        import smc_core_pine_like as core
        res = core.detect_all_signals_pine_like(bars, timeframe='15min')
        inner = (res.get('signals') if isinstance(res, dict) else {}) or {}
        for key in ('structure', 'swing_structure'):
            for ev in (inner.get(key) or []):
                try:
                    idx = int(ev.get('index'))
                except Exception:
                    continue
                if idx in win and str(ev.get('direction')) == 'bear':
                    struct_break += 1
    except Exception:
        pass

    if struct_break:
        v = 'STRUCT_BREAK'
    elif dip >= 0.5 and rec >= 0.5 and cl >= o * 0.999:
        v = 'NOISE_SWEEP'
    elif spk >= 0.5 and fad >= 0.5 and cl <= o * 1.001:
        v = 'NOISE_SPIKE'
    else:
        v = 'NO_EVENT'

    out = {'verdict': v, 'dip_pct': round(dip, 2), 'rec_pct': round(rec, 2),
           'spike_pct': round(spk, 2), 'fall_pct': round(fad, 2),
           'struct_break': struct_break, 'open': o, 'win_low': lo, 'win_high': hi,
           'win_close': cl, 'ts': time.strftime('%Y-%m-%d %H:%M:%S')}
    _CACHE[c] = (now, out)
    return out


def shadow_log(code, rec):
    """追加影子记录（记录-only, 不影响交易）"""
    try:
        SHADOW_LOG.parent.mkdir(parents=True, exist_ok=True)
        row = dict(rec)
        row.setdefault('code', norm_code(code))
        row.setdefault('ts', time.strftime('%Y-%m-%d %H:%M:%S'))
        with SHADOW_LOG.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + '\n')
        return True
    except Exception:
        return False


if __name__ == '__main__':
    import sys
    codes = sys.argv[1:] or ['000652', '001326', '001389', '002373']
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    for c in codes:
        v = verdict(c)
        print(c, '->', json.dumps(v, ensure_ascii=False) if v else 'N/A')
