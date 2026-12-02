# -*- coding: utf-8 -*-
"""R153: 开盘噪声守卫的反事实回测 — 用真实数据回答「该不该豁免开盘影线止损」。

方法（可验证、可复核）:
  对账本里每一笔 SL_HIT / SL_GAP 平仓:
    ① 用日线重放, 定位止损真正被触发的日期 T（low <= active_sl 的首个 bar）
    ② 取该标的 60min 数据（腾讯 m60 count=800, 覆盖 2026-02 起约 200 交易日）
    ③ 判 T 日止损是否发生在**开盘首小时**（60min 第一根 09:30-10:30 的 low 是否破 SL）
        - 不是开盘时段 → 与"开盘噪声"无关, 维持止损, 不计入豁免样本
    ④ 若在开盘首小时: 判该窗口结构属性
        NOISE_SWEEP  : 急跌>=0.5% 且收回>=0.5% 且收在开盘附近 且无 bear 结构确认
        STRUCT_BREAK : 该 60min bar 内出现 CHOCH↓/BOS↓ 确认
    ⑤ 反事实: 若 NOISE_SWEEP → 当日不止损, 从 T+1 继续用同一 SL/TP/持仓上限重放,
       得到"豁免后"的最终收益, 与账本实际收益对比

输出: research/handover/_r153_opening_guard_validation.txt / .json
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r'E:\test\smc_project')
CACHE = ROOT / 'hermes' / 'kline_cache_tencent'
LEDGER = ROOT / 'research' / 'paper_ledger.json'
OUT_TXT = ROOT / 'research' / 'handover' / '_r153_opening_guard_validation.txt'
OUT_JSON = ROOT / 'research' / 'handover' / '_r153_opening_guard_validation.json'

sys.path.insert(0, str(ROOT / 'hermes' / 'scripts'))
sys.path.insert(0, str(ROOT / 'hermes' / 'scripts' / 'v25'))
UA = {'User-Agent': 'Mozilla/5.0'}
MAX_HOLD = 12
FEE = 0.0005

_m60_cache = {}


def norm_code(c):
    return str(c or '').strip().split('.')[0].zfill(6)


def load_daily(code):
    c = norm_code(code)
    p = CACHE / (c + '_SZ_daily_800.json')
    if not p.exists():
        p = CACHE / (c + '_SH_daily_800.json')
    if not p.exists():
        p = CACHE / (c + '_BJ_daily_800.json')
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except Exception:
        return []
    if isinstance(raw, dict):
        raw = raw.get('klines') or raw.get('bars') or []
    out = []
    for b in raw:
        try:
            out.append({'t': str(b.get('t') or b.get('date'))[:8].replace('-', ''),
                        'o': float(b.get('o')), 'h': float(b.get('h')),
                        'l': float(b.get('l')), 'c': float(b.get('c'))})
        except Exception:
            continue
    return out


def fetch_m60(code):
    c = norm_code(code)
    if c in _m60_cache:
        return _m60_cache[c]
    p = 'sh' if c.startswith(('6', '9', '5')) else ('bj' if c.startswith(('8', '4')) else 'sz')
    tc = p + c
    url = 'http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,m60,,800' % tc
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode('utf-8'))
        arr = (((j.get('data') or {}).get(tc) or {}).get('m60') or [])
    except Exception:
        _m60_cache[c] = []
        return []
    out = []
    for k in arr:
        try:
            out.append({'t': str(k[0]), 'o': float(k[1]), 'c': float(k[2]),
                        'h': float(k[3]), 'l': float(k[4])})
        except Exception:
            continue
    _m60_cache[c] = out
    return out


def m60_first_bar(bars, date8):
    """该日 09:30-10:30 首根 60min"""
    for b in bars:
        if b['t'][:8] == date8 and b['t'][8:12] == '1030':
            return b
    return None


def struct_bear_in_bar(bars, date8, bar_time='1030'):
    """该 60min bar 内是否出现 bear CHoCH/BOS 确认"""
    try:
        import smc_core_pine_like as core
        res = core.detect_all_signals_pine_like(bars, timeframe='60min')
        inner = (res.get('signals') if isinstance(res, dict) else {}) or {}
    except Exception:
        return 0
    idx_set = set()
    for i, b in enumerate(bars):
        if b['t'][:8] == date8 and b['t'][8:12] == bar_time:
            idx_set.add(i)
    n = 0
    for key in ('structure', 'swing_structure'):
        for ev in (inner.get(key) or []):
            try:
                idx = int(ev.get('index'))
            except Exception:
                continue
            if idx in idx_set and str(ev.get('direction')) == 'bear':
                n += 1
    return n


def replay(daily, start_i, ep, sl, tp1, tp2, max_hold=MAX_HOLD, skip_i=None):
    """从 start_i 起逐 bar 重放 -> (reason, exit_px, hold, trigger_i)
    skip_i: 若给定, 该 bar 允许触发 TP 但不允许触发 SL（用于"豁免噪声日"）
    """
    active_sl = sl
    tp1_hit = False
    for k in range(start_i, min(len(daily), start_i + max_hold)):
        b = daily[k]
        allow_sl = (skip_i is None) or (k != skip_i)
        if allow_sl:
            if b['l'] <= active_sl:
                if b['o'] < active_sl:      # 跳空穿越
                    return ('SL_GAP', b['o'] * (1 - FEE), k - start_i + 1, k)
                return ('SL_HIT', active_sl * (1 - FEE), k - start_i + 1, k)
        if tp1 and not tp1_hit and b['h'] >= tp1:
            tp1_hit = True
            active_sl = ep
            continue
        if tp2 and b['h'] >= tp2:
            return ('TP2_RUNNER', tp2 * (1 - FEE), k - start_i + 1, k)
    k_end = min(len(daily) - 1, start_i + max_hold - 1)
    return ('TIME_STOP', daily[k_end]['c'] * (1 - FEE), max_hold, k_end)


def main():
    try:
        d = json.loads(LEDGER.read_text(encoding='utf-8'))
        items = d if isinstance(d, list) else (d.get('orders') or [])
    except Exception:
        print('ledger 读取失败')
        return
    rows = [t for t in items if isinstance(t, dict) and str(t.get('status')) == 'CLOSED'
            and str(t.get('exit_reason')) in ('SL_HIT', 'SL_GAP', 'BE')]

    results = []
    for t in rows:
        code = norm_code(t.get('code'))
        daily = load_daily(code)
        if len(daily) < 100:
            continue
        ep = float(t.get('filled_price') or t.get('entry_price') or 0)
        sl = float(t.get('sl1') or t.get('sl_price') or 0)
        tp1 = float(t.get('tp1') or 0) or None
        tp2 = float(t.get('tp2') or 0) or None
        filled = str(t.get('filled_at') or '')[:10].replace('-', '')
        dates = [b['t'] for b in daily]
        if filled not in dates or ep <= 0 or sl <= 0:
            continue
        ei = dates.index(filled)
        if ei + 1 >= len(daily):
            continue

        reason, exit_px, hold, trig_i = replay(daily, ei + 1, ep, sl, tp1, tp2)
        actual_pnl = float(t.get('pnl_pct') or 0)
        trig_date = daily[trig_i]['t']

        m60 = fetch_m60(code)
        fb = m60_first_bar(m60, trig_date) if m60 else None
        rec = {
            'code': code, 'name': t.get('name') or '', 'filled': filled,
            'trigger_date': trig_date, 'reason': reason,
            'entry': ep, 'sl': sl, 'actual_pnl': actual_pnl,
            'opening_touch': None, 'verdict': 'NO_M60_DATA', 'dip_pct': None, 'rec_pct': None,
            'cf_pnl': None,
        }
        if fb:
            # 止损是否在开盘首小时被触及
            opening_touch = fb['l'] <= sl
            rec['opening_touch'] = opening_touch
            o, lo, hi, c = fb['o'], fb['l'], fb['h'], fb['c']
            dip = (o - lo) / o * 100 if o else 0
            recp = (c - lo) / lo * 100 if lo else 0
            rec['dip_pct'] = round(dip, 2)
            rec['rec_pct'] = round(recp, 2)
            sb = struct_bear_in_bar(m60, trig_date)
            rec['struct_break'] = sb
            if not opening_touch:
                rec['verdict'] = 'LATER_IN_DAY'      # 非开盘时段触发, 与噪声无关
            elif sb:
                rec['verdict'] = 'STRUCT_BREAK'
            elif dip >= 0.5 and recp >= 0.5 and c >= o * 0.999:
                rec['verdict'] = 'NOISE_SWEEP'
            else:
                rec['verdict'] = 'NO_OPEN_SWEEP'
            # 反事实: NOISE -> 跳过该日 SL, 从次日继续
            if rec['verdict'] == 'NOISE_SWEEP' and trig_i + 1 < len(daily):
                cf_r, cf_px, cf_hold, cf_i = replay(daily, trig_i + 1, ep, sl, tp1, tp2)
                rec['cf_reason'] = cf_r
                rec['cf_pnl'] = round((cf_px / ep - 1) * 100 - FEE * 100, 4)
        results.append(rec)

    # 汇总
    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 2) if xs else None

    n = len(results)
    ot = [r for r in results if r['opening_touch'] is True]
    noise = [r for r in results if r['verdict'] == 'NOISE_SWEEP']
    brk = [r for r in results if r['verdict'] == 'STRUCT_BREAK']
    later = [r for r in results if r['verdict'] == 'LATER_IN_DAY']
    other = [r for r in results if r['verdict'] in ('NO_OPEN_SWEEP', 'NO_M60_DATA')]
    cf = [r for r in noise if r.get('cf_pnl') is not None]

    lines = [
        '=== R153 开盘噪声守卫反事实回测 %s ===' % time.strftime('%Y-%m-%d %H:%M:%S'),
        '样本: 账本 SL_HIT/SL_GAP/BE 平仓 %d 笔（日线重放定位触发日 + 60min 开盘首小时结构）' % n,
        '',
        '【触发时段分布】',
        '  开盘首小时(09:30-10:30)内触发 SL : %d 笔 (%.1f%%)' % (len(ot), len(ot) / n * 100 if n else 0),
        '  盘中其他时段触发               : %d 笔' % len(later),
        '',
        '【开盘首小时触发单的结构判词】',
        '  NOISE_SWEEP (急跌收回, 结构未破)      : %d 笔  avg 实际 %.2f%%' % (len(noise), avg([r['actual_pnl'] for r in noise]) or 0),
        '  STRUCT_BREAK (CHOCH↓/BOS↓ 确认)      : %d 笔  avg 实际 %.2f%%' % (len(brk), avg([r['actual_pnl'] for r in brk]) or 0),
        '  NO_OPEN_SWEEP (开盘触发但无收回形态)  : %d 笔' % len(other),
        '',
        '【反事实: 若豁免 NOISE_SWEEP 当日止损】',
    ]
    if cf:
        a = avg([r['actual_pnl'] for r in cf])
        b = avg([r['cf_pnl'] for r in cf])
        better = sum(1 for r in cf if r['cf_pnl'] > r['actual_pnl'])
        worse = sum(1 for r in cf if r['cf_pnl'] < r['actual_pnl'])
        lines += [
            '  可豁免样本: %d 笔' % len(cf),
            '  实际(按现规则止损): avg %.2f%% | 合计 %.2f%%' % (a, sum(r['actual_pnl'] for r in cf)),
            '  豁免后(持有到结构真破坏/TP/时间止损): avg %.2f%% | 合计 %.2f%%' % (b, sum(r['cf_pnl'] for r in cf)),
            '  改善笔数 %d / 恶化笔数 %d' % (better, worse),
            '  ⇒ 净效应: %+.2f 个百分点(合计)' % (sum(r['cf_pnl'] for r in cf) - sum(r['actual_pnl'] for r in cf)),
            '',
            '  逐笔明细:',
        ]
        for r in cf:
            lines.append('    %s %s 触发日%s 急跌%.2f%% 收回%.2f%% | 实际 %+.2f%% → 豁免后 %+.2f%% (%s)'
                         % (r['code'], r['name'], r['trigger_date'], r['dip_pct'], r['rec_pct'],
                            r['actual_pnl'], r['cf_pnl'], r.get('cf_reason')))
    else:
        lines.append('  无可豁免样本（开盘首小时无 NOISE_SWEEP 型止损）')

    txt = '\n'.join(lines)
    OUT_TXT.parent.mkdir(parents=True, exist_ok=True)
    OUT_TXT.write_text(txt + '\n', encoding='utf-8')
    json.dump({'n': n, 'opening_touch': len(ot), 'noise': len(noise), 'struct_break': len(brk),
               'later_in_day': len(later), 'rows': results},
              open(OUT_JSON, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    print(txt)


if __name__ == '__main__':
    main()
