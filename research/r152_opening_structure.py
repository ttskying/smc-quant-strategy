# -*- coding: utf-8 -*-
"""R152: 开盘窗口结构判别器 — 用 15min SMC 结构区分「开盘噪声」与「结构真破坏」。

背景（用户 2026-12-02 提出）:
  A 股大量标的开盘先急跌/急涨再回拉，形成"类似时间窗口"的洗盘。当前执行链用
  日线累计 high/low「盘中触过即算」判 SL/TP —— 开盘那根影线一旦印出，当天永远
  算作触发，会被噪声扫掉。

方法（按用户指示：用我们的小周期结构与 SMC 策略，而非拍时间窗口）:
  取 15min bars，用同一套 smc_core_pine_like 引擎判结构：
    - 昨日及更早的 swing 低/高 → 流动性池 (SSL/BSL)
    - 今日开盘窗口 (09:30-10:00 或 10:15) 内:
        * SSL 扫损: 低点跌破前 swing low 后收回其上方 → 扫流动性, 结构未破
        * CHoCH↓ / BOS↓ 在窗口内确认 → 结构真破坏
    - 判词: NOISE_SWEEP(噪声, 应持有) / STRUCT_BREAK(真破坏, 应止损)
           / NO_EVENT(窗口内无异常)

用法:
  python r152_opening_structure.py            # 分析当前持仓
  python r152_opening_structure.py 000652 001326   # 指定代码
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r'E:\test\smc_project')
LEDGER = ROOT / 'research' / 'paper_ledger.json'
OUT = ROOT / 'research' / 'handover' / '_r152_opening_structure.txt'
sys.path.insert(0, str(ROOT / 'hermes' / 'scripts'))
sys.path.insert(0, str(ROOT / 'hermes' / 'scripts' / 'v25'))

UA = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn/'}
WINDOW_END = ('1000', '1015')  # 两个候选窗口终点（HHMM）


def norm_code(code):
    c = str(code or '').strip()
    if '.' in c:
        c = c.split('.')[0]
    return c.zfill(6)


def tc_prefix(code):
    if code.startswith(('6', '9', '5')):
        return 'sh'
    if code.startswith(('8', '4')):
        return 'bj'
    return 'sz'


def fetch_m15(code, count=200):
    """腾讯 15min K线 -> [{t,o,h,l,c,v}]"""
    tc = tc_prefix(code) + code
    url = ('http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m15,,%d' % (tc, count))
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode('utf-8'))
        arr = (((j.get('data') or {}).get(tc) or {}).get('m15') or [])
    except Exception as e:
        return [], str(e)
    bars = []
    for k in arr:
        try:
            bars.append({'t': str(k[0]), 'o': float(k[1]), 'c': float(k[2]),
                         'h': float(k[3]), 'l': float(k[4]), 'v': float(k[5])})
        except Exception:
            continue
    return bars, None


def analyze(code, window='1000'):
    """返回判别结果 dict"""
    code = norm_code(code)
    bars, err = fetch_m15(code)
    if err or len(bars) < 60:
        return {'code': code, 'error': err or ('bars too few: %d' % len(bars))}

    today = time.strftime('%Y%m%d')
    today_idx = [i for i, b in enumerate(bars) if b['t'][:8] == today]
    if not today_idx:
        return {'code': code, 'error': 'no bars for today (%s), last=%s' % (today, bars[-1]['t'])}

    first_i = today_idx[0]
    # 开盘窗口内 bars（时间 <= window）
    win_idx = [i for i in today_idx if int(bars[i]['t'][8:12]) <= int(window)]
    if not win_idx:
        win_idx = [first_i]

    # 用小周期引擎判结构
    try:
        import smc_core_pine_like as core
        res = core.detect_all_signals_pine_like(bars, timeframe='15min')
        inner = res.get('signals') if isinstance(res, dict) else {}
        inner = inner or {}
    except Exception as e:
        return {'code': code, 'error': 'engine: %s' % e}

    swings = inner.get('swings') or {}
    intsw = inner.get('internal_swings') or {}

    def _lv(lst):
        """取最后一个 index < first_i 的摆动点 (字段可能是 idx 或 index)"""
        best = None
        for s in (lst or []):
            try:
                i = int(s.get('idx') if s.get('idx') is not None else s.get('index'))
            except Exception:
                continue
            if i < first_i:
                best = s
        return best

    # 流动性参照：优先 15min 内部摆动点；不足则退回"前 8 根(约2小时)极值"
    ref_low_sw = _lv(intsw.get('lows')) or _lv(swings.get('lows'))
    ref_high_sw = _lv(intsw.get('highs')) or _lv(swings.get('highs'))
    prior = bars[max(0, first_i - 8):first_i]
    ref_low = float(ref_low_sw['price']) if ref_low_sw else (min(b['l'] for b in prior) if prior else None)
    ref_high = float(ref_high_sw['price']) if ref_high_sw else (max(b['h'] for b in prior) if prior else None)
    last_ssl, last_bsl = ref_low, ref_high

    win_low = min(bars[i]['l'] for i in win_idx)
    win_high = max(bars[i]['h'] for i in win_idx)
    win_close = bars[win_idx[-1]]['c']
    open_px = bars[first_i]['o']

    # 用户描述的两种形态（幅度法，不依赖摆动点）
    dip_pct = (open_px - win_low) / open_px * 100 if open_px else 0.0      # 开盘急跌幅度
    rec_pct = (win_close - win_low) / win_low * 100 if win_low else 0.0     # 自低点收回幅度
    spike_pct = (win_high - open_px) / open_px * 100 if open_px else 0.0    # 开盘冲高幅度
    fall_pct = (win_high - win_close) / win_high * 100 if win_high else 0.0  # 自高点回落幅度
    dip_then_recover = dip_pct >= 0.5 and rec_pct >= 0.5 and win_close >= open_px * 0.999
    spike_then_fade = spike_pct >= 0.5 and fall_pct >= 0.5 and win_close <= open_px * 1.001

    # 扫损（结构性）：跌破/突破参照位后收回
    ssl_sweep = bool(last_ssl and win_low < last_ssl and win_close > last_ssl)
    bsl_sweep = bool(last_bsl and win_high > last_bsl and win_close < last_bsl)

    # 窗口内是否出现结构破坏（CHoCH/BOS，方向 bear = 下跌结构确认）
    struct_break = []
    for key in ('structure', 'swing_structure'):
        for ev in (inner.get(key) or []):
            try:
                idx = int(ev.get('index'))
            except Exception:
                continue
            if idx in win_idx and str(ev.get('direction')) == 'bear':
                struct_break.append({'type': ev.get('type'), 'index': idx,
                                     'date': ev.get('date'), 'price': ev.get('break_price')})

    if struct_break:
        verdict = 'STRUCT_BREAK'
    elif dip_then_recover:
        verdict = 'NOISE_SWEEP'
    elif spike_then_fade:
        verdict = 'NOISE_SPIKE'
    elif ssl_sweep:
        verdict = 'NOISE_SWEEP'
    elif bsl_sweep:
        verdict = 'NOISE_SPIKE'
    else:
        verdict = 'NO_EVENT'

    return {
        'code': code, 'bars': len(bars), 'today_bars': len(today_idx),
        'window_end': window, 'window_bars': len(win_idx),
        'open': open_px, 'win_low': win_low, 'win_high': win_high, 'win_close': win_close,
        'last_ssl': last_ssl, 'last_bsl': last_bsl,
        'ssl_sweep': ssl_sweep, 'bsl_sweep': bsl_sweep,
        'dip_pct': round(dip_pct, 2), 'rec_pct': round(rec_pct, 2),
        'spike_pct': round(spike_pct, 2), 'fall_pct': round(fall_pct, 2),
        'dip_then_recover': dip_then_recover, 'spike_then_fade': spike_then_fade,
        'struct_break': struct_break, 'verdict': verdict,
    }


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    codes = args
    if not codes:
        try:
            d = json.loads(LEDGER.read_text(encoding='utf-8'))
            items = d if isinstance(d, list) else (d.get('orders') or [])
            codes = [str(t.get('code')) for t in items
                     if isinstance(t, dict) and str(t.get('status')) in ('FILLED', 'OPEN')]
        except Exception:
            codes = []

    lines = ['=== R152 开盘窗口结构判别 (15min SMC) %s ===' % time.strftime('%Y-%m-%d %H:%M:%S')]
    positions = {}
    try:
        d = json.loads(LEDGER.read_text(encoding='utf-8'))
        items = d if isinstance(d, list) else (d.get('orders') or [])
        for t in items:
            if isinstance(t, dict) and str(t.get('status')) in ('FILLED', 'OPEN'):
                positions[norm_code(t.get('code'))] = t
    except Exception:
        pass

    for c in codes:
        r = analyze(c)
        cc = norm_code(c)
        pos = positions.get(cc) or {}
        lines.append('')
        lines.append('--- %s %s' % (cc, pos.get('name') or ''))
        if r.get('error'):
            lines.append('    ERROR: %s' % r['error'])
            continue
        lines.append('    开盘 %.3f | 窗口(%s) 低%.3f 高%.3f 收%.3f'
                     % (r['open'], r['window_end'], r['win_low'], r['win_high'], r['win_close']))
        lines.append('    急跌%.2f%% → 收回%.2f%% | 冲高%.2f%% → 回落%.2f%%'
                     % (r['dip_pct'], r['rec_pct'], r['spike_pct'], r['fall_pct']))
        lines.append('    流动性参照 SSL=%s BSL=%s | SSL扫损收回=%s | BSL冲高收回=%s | 窗口内bear结构破坏=%d'
                     % (r['last_ssl'], r['last_bsl'], r['ssl_sweep'], r['bsl_sweep'], len(r['struct_break'])))
        if r['struct_break']:
            for sb in r['struct_break']:
                lines.append('      ! %s @%s 破位 %s' % (sb['type'], sb['date'], sb['price']))
        # 与持仓止损对照
        if pos:
            entry = pos.get('filled_price') or pos.get('entry_price')
            sl = pos.get('sl1') or pos.get('sl_price')
            lines.append('    持仓: 入场 %s | SL %s | 窗口低点是否破SL: %s'
                         % (entry, sl, (sl and r['win_low'] <= float(sl))))
            if sl and r['win_low'] <= float(sl):
                if r['verdict'] == 'NOISE_SWEEP':
                    lines.append('    ⇒ 日线SL已被开盘窗口触及, 但15min为 SSL 扫损收回 → 判定【噪声】, 策略上应持有')
                elif r['verdict'] == 'STRUCT_BREAK':
                    lines.append('    ⇒ 日线SL触及且15min确认 bear 结构破坏 → 判定【真破坏】, 应止损')
                else:
                    lines.append('    ⇒ 日线SL触及, 15min 无扫损无结构确认 → 待观察(等收盘确认)')
        lines.append('    ▶ 判词: %s' % r['verdict'])

    txt = '\n'.join(lines)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(txt + '\n', encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(txt)


if __name__ == '__main__':
    main()
