# -*- coding: utf-8 -*-
"""sim_desk.py — SMC 模拟交易看板（新模块, 2026-12-01）

设计原则：**不重复造轮子**，全部复用既有资产：
  - 账本: research/paper_ledger.json（字段最全: sub_signals/anchor_note/tp1-4/sl1-2/
          mark_price/mark_pnl_pct；由 sim_scheduler --loop 每 30s 刷新）
  - K线: hermes/kline_cache_tencent/{sym}_daily_800.json（daily_combo_run 每日刷新）
  - SMC 信号: smc_core_pine_like.detect_all_signals_pine_like（纯内存引擎, 与 /kline 同源）
  - 配色语义: 与 smc_unified.SIG_STYLE 家族色保持一致

对外接口（由 smc_unified.Handler 挂载）:
  load_book()                  -> dict   账本+概览（只含 持仓/挂单/近期平仓）
  build_simtrade_page()        -> str    /simtrade 页面 HTML
  build_chart_option(symbol)   -> dict   ECharts option（服务端生成, 前端只 setOption）

**只绘制持仓/挂单/近期平仓标的**，不拉取无关股票（规避反爬）。
实时价取自账本的 mark_price，不额外发请求。
"""
import json
import sys
import time
from pathlib import Path

# SMC 引擎在 v25/ 子目录（与 smc_unified 同源），显式加路径保证可导入
_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE / 'v25')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

ROOT = Path(r'E:\test\smc_project')
LEDGER = ROOT / 'research' / 'paper_ledger.json'
KLINE_DIR = ROOT / 'hermes' / 'kline_cache_tencent'
REALTIME = ROOT / 'research' / 'realtime_log.json'

ACTIVE_STATUS = ('PENDING_ORDER', 'FILLED', 'OPEN')
RECENT_CLOSED_DAYS = 10

FAMILY_COLOR = {
    'fvg': '#9C27B0', 'ifvg': '#7B1FA2', 'ob': '#2196F3', 'sweep': '#8BC34A',
    'choch': '#00BCD4', 'bos': '#4CAF50', 'mss': '#4FC3F7', 'ote': '#66BB6A',
    'eql': '#B0BEC5', 'lv': '#9E9E9E', 'bpr': '#009688', 'rb': '#FF9800',
    'brk': '#9C27B0', 'pinbar': '#FFD700',
}
FAMILY_LABEL = {
    'fvg': 'FVG', 'ifvg': 'IFVG', 'ob': 'OB', 'sweep': 'Sweep', 'choch': 'CHoCH',
    'bos': 'BOS', 'mss': 'MSS', 'ote': 'OTE', 'eql': 'EQL', 'lv': 'LV',
    'bpr': 'BPR', 'rb': 'RB', 'brk': 'BRK', 'pinbar': 'PB',
}
ZONE_FAMILIES = ('fvg', 'ifvg', 'ob', 'ote', 'bpr', 'rb', 'brk')

STATUS_STYLE = {
    'PENDING_ORDER': ('#d29922', '挂单中'),
    'FILLED': ('#3fb950', '持仓中'),
    'OPEN': ('#58a6ff', '持仓中'),
    'CLOSED': ('#8b949e', '已平仓'),
    'EXPIRED': ('#6e7681', '已过期'),
}

SUB_COLORS = ['#58a6ff', '#d29922', '#3fb950', '#bc8cff', '#f0883e', '#f85149']


def html_escape(x):
    try:
        from html import escape
        return escape(str(x))
    except Exception:
        return str(x)


def _num(v):
    try:
        return float(v) if v not in (None, '') else None
    except Exception:
        return None


def _rnd(v, n=2):
    try:
        return round(float(v), n) if v is not None else None
    except Exception:
        return None


def _norm_symbol(code):
    """000651 -> 000651.SZ / 600141 -> 600141.SH / 83xxxx -> .BJ"""
    c = str(code or '').strip()
    if not c:
        return ''
    if '.' in c:
        return c.upper()
    if c.startswith(('6', '9', '5')):
        return c + '.SH'
    if c.startswith(('8', '4')):
        return c + '.BJ'
    return c + '.SZ'


def load_ledger():
    try:
        raw = json.loads(LEDGER.read_text(encoding='utf-8'))
    except Exception:
        return []
    if isinstance(raw, list):
        return raw
    for k in ('orders', 'entries', 'trades'):
        v = raw.get(k)
        if isinstance(v, list):
            return v
    return []


def _realtime_prices():
    out = {}
    try:
        rows = json.loads(REALTIME.read_text(encoding='utf-8'))
        for r in rows[-800:]:
            c = str((r or {}).get('code') or '')
            p = _num((r or {}).get('price'))
            if c and p:
                out[c] = p
    except Exception:
        pass
    return out


def _days_ago(date_str):
    try:
        s = str(date_str or '')[:10].replace('-', '')
        if len(s) != 8:
            return 9999.0
        t0 = time.mktime(time.strptime(s, '%Y%m%d'))
        return (time.time() - t0) / 86400.0
    except Exception:
        return 9999.0


def _load_klines(symbol, limit=260):
    """-> (bars, dates)；bars 为 ECharts 顺序 [o, c, l, h]"""
    bars, dates, _full = _load_klines_full(symbol, limit)
    return bars, dates


def _load_klines_full(symbol, limit=260):
    """-> (bars_display, dates_display, raw_full)

    返回的 display 只含最后 limit 根，但 raw_full 保留全部（SMC 摆动点检测需要完整历史）。
    """
    fp = KLINE_DIR / (symbol.replace('.', '_') + '_daily_800.json')
    if not fp.exists():
        return [], [], []
    try:
        raw = json.loads(fp.read_text(encoding='utf-8'))
    except Exception:
        return [], [], []
    if isinstance(raw, dict):
        raw = raw.get('klines') or raw.get('bars') or []
    if not raw:
        return [], [], []
    dates, bars = [], []
    for b in raw[-limit:]:
        d = str((b or {}).get('t') or (b or {}).get('date') or '')[:10].replace('-', '')
        try:
            o = float(b.get('o') if b.get('o') is not None else b.get('open'))
            c = float(b.get('c') if b.get('c') is not None else b.get('close'))
            l = float(b.get('l') if b.get('l') is not None else b.get('low'))
            h = float(b.get('h') if b.get('h') is not None else b.get('high'))
        except Exception:
            continue
        if not d:
            continue
        dates.append(d)
        bars.append([o, c, l, h])
    return bars, dates, raw


def _normalize_sigs(res, offset, n):
    """把 smc_core_pine_like 的分类字典归一化成扁平事件列表（展示窗口坐标）。

    输出每项: family, type, idx, low, high, price, direction, pivot_idx, tt
    """
    out = []
    if not isinstance(res, dict):
        return out

    def ix(v):
        try:
            j = int(v) - offset
        except Exception:
            return None
        return j if 0 <= j < n else None

    def add(fam, typ, idx, low, high, price, direction, pivot_idx=None, extra=''):
        j = ix(idx)
        if j is None:
            return
        out.append({'family': fam, 'type': typ, 'idx': j,
                    'low': _num(low), 'high': _num(high), 'price': _num(price),
                    'direction': str(direction or ''),
                    'pivot_idx': ix(pivot_idx) if pivot_idx is not None else None,
                    'extra': extra})

    # 结构: BOS / CHOCH / MSS（取 swing_structure 优先, 避免与 structure 重复）
    seen_struct = set()
    for key in ('swing_structure', 'structure'):
        for ev in (res.get(key) or []):
            if not isinstance(ev, dict):
                continue
            typ = str(ev.get('type') or 'BOS').upper()
            fam = {'BOS': 'bos', 'CHOCH': 'choch', 'MSS': 'mss'}.get(typ, 'bos')
            _k = (fam, ev.get('index'), ev.get('direction'))
            if _k in seen_struct:
                continue
            seen_struct.add(_k)
            add(fam, typ + '_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('break_price'), ev.get('break_price'),
                ev.get('price'), ev.get('direction'), ev.get('swing_idx'),
                extra='破位 ' + str(ev.get('break_price')) + ' ｜ 枢轴 ' + str(ev.get('swing_price')))

    for ev in (res.get('fvgs') or []):
        if isinstance(ev, dict):
            add('fvg', 'FVG_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('bprs') or []):
        if isinstance(ev, dict):
            add('bpr', 'BPR_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('obs') or []):
        if isinstance(ev, dict):
            add('ob', 'OB_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'),
                extra='来源 ' + str(ev.get('source_event') or ''))
    for ev in (res.get('otes') or []):
        if isinstance(ev, dict):
            add('ote', 'OTE_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('liquidity_voids') or []):
        if isinstance(ev, dict):
            add('lv', 'LV_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('breakers') or []):
        if isinstance(ev, dict):
            add('brk', 'BRK_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('rejection_blocks') or []):
        if isinstance(ev, dict):
            add('rb', 'RB_' + str(ev.get('direction') or ''), ev.get('index'),
                ev.get('zone_low'), ev.get('zone_high'), ev.get('mid'), ev.get('direction'))
    for ev in (res.get('sweeps') or []):
        if isinstance(ev, dict):
            add('sweep', 'SWEEP_' + str(ev.get('subtype') or ''), ev.get('index'),
                ev.get('wick_low'), ev.get('price'), ev.get('price'), ev.get('direction'),
                extra='扫 ' + str(ev.get('pool') or '') + ' 池')
    for ev in (res.get('eqh_eql') or []):
        if isinstance(ev, dict):
            add('eql', str(ev.get('type') or 'EQ'), ev.get('index'),
                ev.get('level'), ev.get('level'), ev.get('price'), ev.get('direction'))
    return out


def _detect_signals(symbol, limit=260):
    """在**完整历史**上跑 SMC 引擎，返回 (规范化事件列表, offset)。"""
    try:
        import smc_core_pine_like as core
    except Exception:
        return [], 0
    _bars, _dates, raw = _load_klines_full(symbol, limit)
    if not raw:
        return [], 0
    offset = max(0, len(raw) - limit)
    try:
        res = core.detect_all_signals_pine_like(raw, timeframe='daily')
    except Exception:
        return [], offset
    # 引擎返回两层: {'signals': {...15类...}, 'summary': {...}}
    inner = res.get('signals') if isinstance(res, dict) else None
    if inner is None:
        inner = res if isinstance(res, dict) else {}
    return _normalize_sigs(inner, offset, min(limit, len(raw))), offset


def _price_ctx(symbol, mark):
    """现价 + 当日涨跌幅（相对昨收）。

    返回 {price, price_src, day_chg_pct, prev_close, today_bar}
    价格来源优先级: 调用方传入的 mark(账本 mark_price / 实时日志) > 日K最后一根收盘
    """
    bars, dates = _load_klines(symbol, 260)
    if not bars:
        return {'price': mark, 'price_src': 'ledger' if mark else None,
                'day_chg_pct': None, 'prev_close': None, 'today_bar': False}
    today = time.strftime('%Y%m%d')
    last_d, last_c = dates[-1], bars[-1][1]
    prev_c = bars[-2][1] if len(bars) >= 2 else None
    if last_d == today:
        # 日K已含今日 → 今日收盘 vs 昨日收盘
        px = last_c
        base = prev_c
        today_bar = True
    else:
        # 日K不含今日 → 用传入的实时价 vs 日K最后收盘(昨收)
        px = mark or last_c
        base = last_c
        today_bar = False
    chg = None
    if px and base and base > 0:
        try:
            chg = (float(px) / float(base) - 1) * 100.0
        except Exception:
            chg = None
    return {
        'price': px,
        'price_src': ('realtime' if (mark and not today_bar) else ('daily_close' if today_bar else 'daily_close')),
        'day_chg_pct': _rnd(chg),
        'prev_close': base,
        'today_bar': today_bar,
    }


def load_book():
    """账本 + 概览；只保留持仓/挂单/近期平仓。"""
    led = load_ledger()
    rt = _realtime_prices()

    rows = []
    for t in led:
        if not isinstance(t, dict):
            continue
        st = str(t.get('status') or '')
        if st in ACTIVE_STATUS:
            pass
        elif st == 'CLOSED' and _days_ago(t.get('filled_at') or t.get('signal_date')) <= RECENT_CLOSED_DAYS:
            pass
        else:
            continue

        code = str(t.get('code') or '')
        sym = _norm_symbol(code)
        entry = _num(t.get('filled_price')) or _num(t.get('entry_price'))
        mark = _num(t.get('mark_price')) or rt.get(code)
        pnl = _num(t.get('mark_pnl_pct'))
        if pnl is None and st == 'CLOSED':
            pnl = _num(t.get('pnl_pct'))
        if pnl is None and entry and mark:
            try:
                pnl = (mark / entry - 1) * 100.0
            except Exception:
                pnl = None
        # R155: 现价 + 当日涨跌幅（挂单/无 mark 的标的也能显示）
        _pc = _price_ctx(sym, mark)
        if mark is None and _pc.get('price'):
            mark = _pc['price']

        subs = t.get('sub_signals') or []
        if not isinstance(subs, list):
            subs = []

        rows.append({
            'symbol': sym,
            'code': code,
            'name': t.get('name') or '',
            'status': st,
            'status_text': STATUS_STYLE.get(st, ('#8b949e', st))[1],
            'status_color': STATUS_STYLE.get(st, ('#8b949e', st))[0],
            'combo': t.get('signal_combo') or '',
            'signal_date': str(t.get('signal_date') or '')[:10],
            'pick_date': str(t.get('pick_date') or '')[:10],
            'trigger': t.get('trigger') or '',
            'order_type': t.get('order_type') or '',
            'entry': _num(t.get('entry_price')),
            'filled': _num(t.get('filled_price')),
            'filled_at': str(t.get('filled_at') or ''),
            'mark': _num(mark),
            'pnl_pct': _rnd(pnl),
            # R155: 当日涨跌幅（相对昨收）+ 来源标注
            'day_chg_pct': _pc.get('day_chg_pct'),
            'prev_close': _pc.get('prev_close'),
            'price_src': _pc.get('price_src'),
            'exit_reason': t.get('exit_reason') or '',
            'tp1': _num(t.get('tp1')), 'tp2': _num(t.get('tp2')),
            'tp3': _num(t.get('tp3')), 'tp4': _num(t.get('tp4')) or _num(t.get('tp_price')),
            'sl1': _num(t.get('sl1')) or _num(t.get('sl_price')), 'sl2': _num(t.get('sl2')),
            'anchor_note': t.get('anchor_note') or '',
            'sub_signals': subs,
            'stage': t.get('stage') or '',
            'adx_span': t.get('adx_span'),
            'v_ratio': t.get('v_ratio'),
            'weekly_trend': t.get('weekly_trend') or '',
            'insider_hint': t.get('insider_hint') or '',
        })

    rows.sort(key=lambda r: (0 if r['status'] in ACTIVE_STATUS else 1, r['symbol']))

    pnls = [r['pnl_pct'] for r in rows if r['pnl_pct'] is not None]
    wins = [p for p in pnls if p > 0]
    try:
        lmt = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(LEDGER.stat().st_mtime)) if LEDGER.exists() else '-'
    except Exception:
        lmt = '-'

    summary = {
        'pending': sum(1 for r in rows if r['status'] == 'PENDING_ORDER'),
        'holding': sum(1 for r in rows if r['status'] in ('FILLED', 'OPEN')),
        'closed_recent': sum(1 for r in rows if r['status'] == 'CLOSED'),
        'total': len(rows),
        'avg_pnl': _rnd(sum(pnls) / len(pnls)) if pnls else None,
        'win_rate': _rnd(len(wins) / len(pnls) * 100) if pnls else None,
        'best': _rnd(max(pnls)) if pnls else None,
        'worst': _rnd(min(pnls)) if pnls else None,
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        'ledger_mtime': lmt,
    }

    charts, seen = [], set()
    for r in rows:
        sym = r['symbol']
        if not sym or sym in seen:
            continue
        seen.add(sym)
        if (KLINE_DIR / (sym.replace('.', '_') + '_daily_800.json')).exists():
            charts.append(sym)

    return {'summary': summary, 'rows': rows, 'charts': charts}


def _stats(pnls):
    """一组盈亏% -> 结算指标。等权单笔口径。"""
    ps = [p for p in pnls if p is not None]
    n = len(ps)
    if not n:
        return {'n': 0}
    wins = [p for p in ps if p > 0]
    losses = [p for p in ps if p < 0]
    gp = sum(wins)
    gl = -sum(losses)
    srt = sorted(ps)
    median = srt[n // 2] if n % 2 else (srt[n // 2 - 1] + srt[n // 2]) / 2.0
    return {
        'n': n,
        'avg': _rnd(sum(ps) / n),
        'median': _rnd(median),
        'cum': _rnd(sum(ps)),
        'wr': _rnd(len(wins) / n * 100),
        'gp': _rnd(gp),
        'gl': _rnd(gl),
        'pf': _rnd(gp / gl) if gl > 0 else None,
        'avg_win': _rnd(gp / len(wins)) if wins else None,
        'avg_loss': _rnd(-gl / len(losses)) if losses else None,
        'expectancy': _rnd(sum(ps) / n),
        'best': _rnd(max(ps)),
        'worst': _rnd(min(ps)),
        'win_n': len(wins),
        'loss_n': len(losses),
    }


def _max_drawdown(curve):
    """curve: 累计% 序列 -> 最大回撤(百分点)"""
    peak = -1e9
    mdd = 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    return _rnd(mdd)


def load_settlement():
    """完整结算：已实现盈亏、分布、曲线、未成交与未实现。

    口径说明（页面会标注）：
      - 单笔等权：每笔权重相同，平均=简单平均，累计=各笔 pnl% 直接相加
      - 逐月按 **signal_date 月份** 分组（exit_date 仅 58/138 条历史记录有）
      - 权益曲线排序：exit_date → filled_at → signal_date
    """
    led = load_ledger()
    rt = _realtime_prices()

    closed, expired, pending, open_pos = [], [], [], []
    for t in led:
        if not isinstance(t, dict):
            continue
        st = str(t.get('status') or '')
        if st == 'CLOSED':
            closed.append(t)
        elif st == 'EXPIRED':
            expired.append(t)
        elif st == 'PENDING_ORDER':
            pending.append(t)
        elif st in ('FILLED', 'OPEN'):
            open_pos.append(t)

    def _dkey(t):
        return (str(t.get('exit_date') or '')[:10].replace('-', '')
                or str(t.get('filled_at') or '')[:10].replace('-', '')
                or str(t.get('signal_date') or '')[:10].replace('-', ''))

    closed.sort(key=_dkey)

    pnls = []
    for t in closed:
        p = _num(t.get('pnl_pct'))
        if p is None:
            p = _num(t.get('pnl'))
        pnls.append(p)

    overall = _stats(pnls)

    # 累计曲线：等权累加（百分点） + 复利净值（贴近真实结算）
    curve, cum, eq = [], 0.0, 1.0
    for i, (t, p) in enumerate(zip(closed, pnls)):
        if p is None:
            continue
        cum += p
        eq *= (1.0 + p / 100.0)
        curve.append({'i': i + 1, 'date': _dkey(t), 'code': str(t.get('code') or ''),
                      'pnl': _rnd(p), 'cum': _rnd(cum),
                      'cum_c': _rnd((eq - 1.0) * 100.0),
                      'eq': _rnd(eq, 4)})
    overall['mdd'] = _max_drawdown([c['cum'] for c in curve]) if curve else None
    overall['mdd_c'] = _max_drawdown([c['cum_c'] for c in curve]) if curve else None
    overall['cum_compound'] = curve[-1]['cum_c'] if curve else None

    # 按出场原因
    by_reason = {}
    for t, p in zip(closed, pnls):
        r = str(t.get('exit_reason') or 'UNKNOWN')
        by_reason.setdefault(r, []).append(p)
    by_reason = {k: _stats(v) for k, v in sorted(by_reason.items(), key=lambda kv: -len(kv[1]))}

    # 按组合类型
    by_combo = {}
    for t, p in zip(closed, pnls):
        c = str(t.get('signal_combo') or 'UNKNOWN')
        by_combo.setdefault(c, []).append(p)
    by_combo = {k: _stats(v) for k, v in sorted(by_combo.items(), key=lambda kv: -len(kv[1]))}

    # 按月（信号月）
    by_month = {}
    for t, p in zip(closed, pnls):
        m = str(t.get('signal_date') or '')[:7].replace('-', '') or '未知'
        m = m[:4] + '-' + m[4:6] if len(m) == 6 else m
        by_month.setdefault(m, []).append(p)
    by_month = {k: _stats(v) for k, v in sorted(by_month.items())}

    # 按阶段
    by_stage = {}
    for t, p in zip(closed, pnls):
        s = str(t.get('stage') or 'UNKNOWN')
        by_stage.setdefault(s, []).append(p)
    by_stage = {k: _stats(v) for k, v in sorted(by_stage.items(), key=lambda kv: -len(kv[1]))}

    # 未实现（持仓浮盈）
    unreal, unreal_rows = 0.0, []
    for t in open_pos:
        code = str(t.get('code') or '')
        entry = _num(t.get('filled_price')) or _num(t.get('entry_price'))
        mark = _num(t.get('mark_price')) or rt.get(code)
        p = _num(t.get('mark_pnl_pct'))
        if p is None and entry and mark:
            p = (mark / entry - 1) * 100.0
        if p is not None:
            unreal += p
            unreal_rows.append({'symbol': _norm_symbol(code), 'name': t.get('name') or '',
                                'pnl': _rnd(p)})

    # 挂单转化（漏斗）
    total = len(closed) + len(expired) + len(pending) + len(open_pos)
    funnel = {
        'total': total,
        'closed': len(closed),
        'expired': len(expired),
        'pending': len(pending),
        'holding': len(open_pos),
        'fill_rate': _rnd(len(closed) / total * 100) if total else None,
        'expire_rate': _rnd(len(expired) / total * 100) if total else None,
    }

    # 过期原因归类（若记录里带 not_filled_reason）
    exp_reason = {}
    for t in expired:
        r = str(t.get('not_filled_reason') or t.get('exit_reason') or '未触价/超时')
        exp_reason[r] = exp_reason.get(r, 0) + 1

    # 连盈/连亏
    streak_w = streak_l = cur_w = cur_l = 0
    for p in pnls:
        if p is None:
            continue
        if p > 0:
            cur_w += 1
            cur_l = 0
        elif p < 0:
            cur_l += 1
            cur_w = 0
        streak_w = max(streak_w, cur_w)
        streak_l = max(streak_l, cur_l)

    return {
        'overall': overall,
        'by_reason': by_reason,
        'by_combo': by_combo,
        'by_month': by_month,
        'by_stage': by_stage,
        'curve': curve,
        'unrealized': {'sum': _rnd(unreal), 'n': len(unreal_rows), 'rows': unreal_rows},
        'funnel': funnel,
        'expire_reasons': exp_reason,
        'streak': {'max_win': streak_w, 'max_loss': streak_l},
        'generated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
    }


def _reason_text(rec):
    combo = str(rec.get('combo') or '')
    if 'BUYBACK' in combo or 'HOLDER' in combo:
        base = ('内部人底部确认（增持/回购）：要求 ①事件前处于 ACCUM/DOWNTREND 吸筹下跌阶段 '
                '②ADX≥20 趋势强度确认 ③披露后挂单等回踩，不追高')
    elif 'CONTINUATION' in combo:
        base = '大资金趋势维护：MARKUP 放量拉升阶段回踩结构支撑（VWAP 强势 + 低波动健康）'
    else:
        base = 'SMC 结构信号：SSL 扫损吸筹 + 三周期链确认'
    return (base + '<br>阶段 ' + str(rec.get('stage') or '-')
            + ' ｜ ADX跨度 ' + str(rec.get('adx_span', '-'))
            + ' ｜ 量比 ' + str(rec.get('v_ratio', '-'))
            + ' ｜ 周线趋势 ' + str(rec.get('weekly_trend') or '-'))


def build_chart_option(symbol, limit=260, zone_window=150):
    """服务端生成 ECharts option。

    图层(下→上): K线 → SMC区间(FVG/OB/OTE/BPR) → 结构线(BOS/CHoCH/Sweep/EQL)
              → 交易点(①信号②买入③卖出 + S1..Sn) → 价格线(入场/TP1-4/SL1-2)
    """
    book = load_book()
    rec = next((r for r in book['rows'] if r['symbol'] == symbol), None)

    bars, dates, _raw = _load_klines_full(symbol, limit)
    if not bars:
        return {'error': 'no kline cache', 'symbol': symbol}

    sigs, offset = _detect_signals(symbol, limit)
    dmap = {d: i for i, d in enumerate(dates)}
    n = len(dates)
    lo_d = dates[max(0, n - zone_window)] if dates else ''

    def _ix(v):
        """完整坐标 -> 展示窗口坐标（越界返回 None）"""
        try:
            j = int(v) - offset
        except Exception:
            return None
        return j if 0 <= j < n else None

    zones, lines, points = [], [], []

    for s in sigs:
        fam = str(s.get('family') or '')
        typ = str(s.get('type') or '')
        idx = s.get('idx')
        if idx is None:
            continue
        d = dates[idx]
        if lo_d and d < lo_d:
            continue

        col = FAMILY_COLOR.get(fam, '#8b949e')
        lab = FAMILY_LABEL.get(fam, (fam or '?').upper())
        price = s.get('price')
        up = s.get('high') or price
        low = s.get('low') or price
        direction = str(s.get('direction') or '')
        tt = ('<b>' + typ + '</b> ' + lab + ' @' + d
              + '<br>方向 ' + (direction or '-')
              + ' ｜ 区间 ' + str(low) + ' ~ ' + str(up)
              + (('<br>' + s['extra']) if s.get('extra') else ''))

        if fam in ZONE_FAMILIES and up and low and up > low:
            end_i = min(n - 1, idx + 60)
            zones.append({
                'itemStyle': {'color': col, 'opacity': 0.13},
                'label': {'show': True, 'position': 'insideTop', 'color': col,
                          'fontSize': 9, 'formatter': lab},
                'tooltip': {'formatter': tt},
                'data': [[{'xAxis': d, 'yAxis': low}, {'xAxis': dates[end_i], 'yAxis': up}]],
            })
        else:
            ls = s.get('pivot_idx')
            le = idx
            l_s_p = price
            l_e_p = price
            drawn = False
            if ls is not None and le is not None and ls < le and price:
                lines.append({
                    'coord': [[dates[ls], price], [dates[le], price]],
                    'lineStyle': {'color': col, 'width': 1.6,
                                  'type': 'solid' if fam in ('bos', 'choch') else 'dashed'},
                    'label': {'show': True, 'formatter': lab, 'color': col,
                              'fontSize': 9, 'position': 'middle'},
                    'tooltip': {'formatter': tt},
                })
                drawn = True
            if not drawn and price:
                lines.append({
                    'yAxis': price,
                    'lineStyle': {'color': col, 'width': 1, 'type': 'dashed', 'opacity': 0.5},
                    'label': {'show': True, 'formatter': lab, 'color': col,
                              'fontSize': 9, 'position': 'end'},
                    'tooltip': {'formatter': tt},
                })

        points.append({
            'coord': [d, price if price else bars[idx][1]],
            'symbol': 'circle', 'symbolSize': 6,
            'itemStyle': {'color': col, 'borderColor': '#0a0e14', 'borderWidth': 1},
            'label': {'show': False},
            'tooltip': {'formatter': tt},
        })

    tp_lines = []
    _seen_px = set()

    def _add_px_line(v, label, color, pos, note, width=1, dash='dashed'):
        """价格线去重：同一价位只画一条（TP3/TP4 常同价）"""
        try:
            k = round(float(v), 3)
        except Exception:
            return
        if k in _seen_px:
            return
        _seen_px.add(k)
        tp_lines.append({
            'yAxis': v,
            'lineStyle': {'color': color, 'width': width, 'type': dash},
            'label': {'formatter': label, 'color': color, 'fontSize': 9, 'position': pos},
            'tooltip': {'formatter': '<b>' + label + '</b><br>' + note},
        })

    if rec:
        reason = _reason_text(rec)
        st_col = rec['status_color']

        sig_d = str(rec['signal_date'] or '').replace('-', '')
        if sig_d in dmap:
            i0 = dmap[sig_d]
            points.insert(0, {
                'coord': [sig_d, bars[i0][1]], 'symbol': 'pin', 'symbolSize': 44,
                'itemStyle': {'color': '#58a6ff'},
                'label': {'show': True, 'formatter': '1', 'color': '#fff',
                          'fontSize': 12, 'fontWeight': 'bold'},
                'tooltip': {'formatter': ('<b>① 信号日 ' + sig_d + '</b><br>组合 ' + str(rec['combo'])
                                          + '<br>' + reason + '<br>触发 ' + str(rec['trigger']))},
            })

        fill_d = str(rec['filled_at'] or '')[:10].replace('-', '')
        if fill_d in dmap:
            i1 = dmap[fill_d]
            points.insert(1, {
                'coord': [fill_d, bars[i1][1]], 'symbol': 'pin', 'symbolSize': 44,
                'itemStyle': {'color': st_col},
                'label': {'show': True, 'formatter': '2', 'color': '#fff',
                          'fontSize': 12, 'fontWeight': 'bold'},
                'tooltip': {'formatter': ('<b>② 买入 ' + fill_d + '</b><br>成交价 '
                                          + str(rec['filled'] or rec['entry'])
                                          + '<br>' + reason + '<br>订单类型 ' + str(rec['order_type']))},
            })

        if rec['status'] == 'CLOSED':
            exit_d = str(rec['filled_at'] or '')[:10].replace('-', '')
            if exit_d in dmap:
                ie = dmap[exit_d]
                points.insert(2, {
                    'coord': [exit_d, bars[ie][1]], 'symbol': 'pin', 'symbolSize': 44,
                    'itemStyle': {'color': '#f85149'},
                    'label': {'show': True, 'formatter': '3', 'color': '#fff',
                              'fontSize': 12, 'fontWeight': 'bold'},
                    'tooltip': {'formatter': ('<b>③ 卖出</b><br>原因 ' + str(rec['exit_reason'])
                                              + '<br>净盈亏 ' + str(rec['pnl_pct']) + '%')},
                })

        for si, sub in enumerate(rec['sub_signals'][:6]):
            sub = sub if isinstance(sub, dict) else {}
            sd = str(sub.get('date') or '').replace('-', '')
            if sd not in dmap:
                continue
            iss = dmap[sd]
            points.append({
                'coord': [sd, bars[iss][1]], 'symbol': 'circle', 'symbolSize': 13,
                'itemStyle': {'color': SUB_COLORS[si % len(SUB_COLORS)],
                              'borderColor': '#0a0e14', 'borderWidth': 1},
                'label': {'show': True, 'formatter': 'S' + str(si + 1),
                          'color': '#fff', 'fontSize': 8},
                'tooltip': {'formatter': ('<b>S' + str(si + 1) + ' ' + str(sub.get('name', ''))
                                          + '</b><br>日期 ' + str(sub.get('date', ''))
                                          + '<br>' + str(sub.get('detail', '')))},
            })

        if rec['entry']:
            _add_px_line(rec['entry'], '入场 ' + str(rec['entry']), '#d29922',
                         'insideEndTop', '入场价（挂单成交 / 次日开盘兜底）', width=1.4, dash='solid')
        for key, lab, colr, note in (
            ('tp1', 'TP1', '#3fb950', '最近 swing high（第一结构目标）'),
            ('tp2', 'TP2', '#2ea043', 'FVG 上沿 / 次近 swing high'),
            ('tp3', 'TP3', '#1f883d', '前高 / 流动性池 BSL'),
            ('tp4', 'TP4', '#56d364', '60日结构前高（runner 远端流动性）'),
        ):
            v = rec.get(key)
            if v:
                _add_px_line(v, lab + ' ' + str(v), colr, 'insideEndBottom', note)
        for key, lab, colr, note in (
            ('sl1', 'SL1', '#f85149', '最近 swing low×0.99（结构止损）'),
            ('sl2', 'SL2', '#ff6b6b', 'FVG 下沿 / 深层 swing low（深止损）'),
        ):
            v = rec.get(key)
            if v:
                _add_px_line(v, lab + ' ' + str(v), colr, 'insideEndTop', note)

    zoom_start = max(0, 100 - int(90 * 100 / max(1, n)))
    series = {
        'name': 'K线', 'type': 'candlestick', 'data': bars,
        'itemStyle': {'color': '#f85149', 'color0': '#3fb950',
                      'borderColor': '#f85149', 'borderColor0': '#3fb950'},
    }
    if zones:
        series['markArea'] = {'silent': True, 'data': zones}
    ml = tp_lines + lines
    if ml:
        series['markLine'] = {'silent': True, 'symbol': ['none', 'none'], 'data': ml}
    if points:
        series['markPoint'] = {'silent': True, 'data': points}

    title = symbol + (' ' + rec['name'] if rec and rec['name'] else '')
    if rec:
        title += ' — ' + rec['status_text']
        _px = rec.get('mark')
        _chg = rec.get('day_chg_pct')
        if _px:
            title += ' ｜ 现价 ' + ('%.2f' % _px)
        if _chg is not None:
            title += ' (' + ('%+.2f%%' % _chg) + ')'

    return {
        'animation': False,
        'backgroundColor': '#0a0e14',
        'title': {'text': title, 'left': 8, 'top': 4,
                  'textStyle': {'color': '#c9d1d9', 'fontSize': 12, 'fontWeight': 'normal'}},
        'tooltip': {'trigger': 'item', 'backgroundColor': 'rgba(19,24,32,0.96)',
                    'borderColor': '#30363d',
                    'textStyle': {'color': '#c9d1d9', 'fontSize': 11}},
        'grid': {'left': 58, 'right': 82, 'top': 34, 'bottom': 46},
        'xAxis': {'type': 'category', 'data': dates, 'boundaryGap': True,
                  'axisLine': {'lineStyle': {'color': '#30363d'}},
                  'axisLabel': {'color': '#8b949e', 'fontSize': 9},
                  'splitLine': {'show': False}},
        'yAxis': {'scale': True, 'position': 'right',
                  'axisLine': {'lineStyle': {'color': '#30363d'}},
                  'axisLabel': {'color': '#8b949e', 'fontSize': 9},
                  'splitLine': {'lineStyle': {'color': 'rgba(48,54,61,0.5)'}}},
        'dataZoom': [
            {'type': 'inside', 'start': zoom_start, 'end': 100},
            {'type': 'slider', 'height': 15, 'bottom': 8,
             'start': zoom_start, 'end': 100,
             'borderColor': '#30363d', 'fillerColor': 'rgba(57,211,83,0.15)',
             'handleStyle': {'color': '#39d353'},
             'textStyle': {'color': '#8b949e', 'fontSize': 9}},
        ],
        'series': [series],
        '_meta': {'symbol': symbol, 'bars': n, 'signals': len(sigs),
                  'zones': len(zones), 'lines': len(ml), 'points': len(points),
                  'status': rec['status'] if rec else None},
    }


PAGE_SHELL = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>SMC 模拟交易看板</title>
<style>
:root{--bg:#0a0e14;--card:#131820;--border:#1e2a3a;--text:#c9d1d9;--accent:#39d353;--red:#f85149;--blue:#58a6ff}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font:13px -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;line-height:1.5}
nav{background:var(--card);border-bottom:2px solid var(--border);display:flex;align-items:center;padding:0 16px;flex-wrap:wrap;gap:2px}
nav .brand{font-weight:700;color:var(--accent);padding:12px 14px 12px 0}
nav a{color:var(--text);text-decoration:none;padding:12px 10px;font-size:12px}
nav a:hover{color:var(--blue)}
nav a.active{color:var(--accent);border-bottom:2px solid var(--accent)}
.container{max-width:1800px;margin:0 auto;padding:14px}
.card{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:12px;margin-bottom:12px}
h2{font-size:15px;margin-bottom:8px} h3{font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:10px;margin-bottom:12px}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:6px;padding:10px;text-align:center}
.kpi .kv{font-size:18px;font-weight:700} .kpi .kl{font-size:11px;color:#8b949e;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:12px}
th{text-align:left;color:#8b949e;font-weight:500;padding:6px 8px;border-bottom:1px solid var(--border);white-space:nowrap;font-size:11px}
td{padding:6px 8px;border-bottom:1px solid rgba(30,42,58,0.6);vertical-align:top}
tr:hover td{background:rgba(88,166,255,0.04)}
.mono{font-family:ui-monospace,Consolas,monospace}
.chartbox{width:100%;height:430px}
.meta{font-size:11px;color:#8b949e;margin-top:4px}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:11px;color:#8b949e;margin:6px 0 0}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:middle}
</style></head><body>
<nav><span class="brand">SMC 模拟交易</span>
<a href="/">仪表</a><a href="/kline">K线</a><a href="/monitor">选股</a>
<a href="/trade">💰交易</a><a href="/simtrade" class="active">📈模拟看板</a><a href="/audit">研究审计</a></nav>
<div class="container">

<div class="card" style="border-left:3px solid #39d353">
<h2>📈 SMC 自动化模拟交易看板</h2>
<p style="color:#8b949e;font-size:12px">数据源：<b>research/paper_ledger.json</b>（账本，每 30s 由 sim_scheduler 刷新持仓标记价）
＋ <b>kline_cache_tencent</b>（日K）＋ <b>smc_core_pine_like</b>（SMC 信号引擎，与 /kline 同源）。
只绘制<b>持仓 / 挂单 / 近期平仓</b>标的，不拉取无关股票 —— 规避反爬。
账本更新 __LEDGER_MTIME__ ｜ 页面生成 __GENTIME__</p>
<div class="legend">
<span><i style="background:#9C27B0"></i>FVG 缺口</span>
<span><i style="background:#2196F3"></i>OB 订单块</span>
<span><i style="background:#66BB6A"></i>OTE 黄金分割</span>
<span><i style="background:#4CAF50"></i>BOS 结构突破</span>
<span><i style="background:#00BCD4"></i>CHoCH 性格转换</span>
<span><i style="background:#8BC34A"></i>Sweep 扫损</span>
<span><i style="background:#B0BEC5"></i>EQL 等低点</span>
<span>①②③ 信号/买入/卖出 ｜ S1..Sn 子信号链</span>
</div>
</div>

<div class="kpis">__KPI__</div>

__SETTLE__

<div class="card"><h2>持仓 / 挂单 / 近期平仓</h2>
<table><thead><tr>
<th>状态</th><th>代码</th><th>名称</th><th>组合逻辑</th><th>信号日</th><th>入场价</th><th>现价 / 涨跌幅</th>
<th>持仓盈亏</th><th>分层 TP</th><th>分层 SL</th><th>出场原因</th>
</tr></thead><tbody>__TABLE__</tbody></table></div>

<h2 style="margin:16px 0 8px">逐股 K 线（SMC 结构 + 买卖点 + TP/SL）</h2>
__CHARTS__

<h2 style="margin:16px 0 8px">完整交易逻辑与 SMC 解释</h2>
__DETAILS__

</div>
<script src="/echarts.js"></script>
<script>
var CHARTS = __CHARTS_JS__;
var chartsInst = {};
function initOne(sym){
  var dom = document.getElementById('chart_'+sym.replace(/\\./g,'_'));
  var meta = document.getElementById('meta_'+sym.replace(/\\./g,'_'));
  if(!dom) return Promise.resolve();
  return fetch('/api/sim_chart?symbol='+encodeURIComponent(sym)+'&bars=260')
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(d && d.error){ if(meta) meta.textContent = sym+' 图表不可用: '+d.error; return; }
      var inst = echarts.init(dom, null, {renderer:'canvas'});
      inst.setOption(d);
      chartsInst[sym] = inst;
      var m = d._meta || {};
      if(meta) meta.textContent = sym+' ｜ K线 '+m.bars+' 根 ｜ SMC信号 '+m.signals
        +' ｜ 区间块 '+m.zones+' ｜ 结构线 '+m.lines+' ｜ 标记点 '+m.points;
    })
    .catch(function(e){ if(meta) meta.textContent = sym+' 加载失败: '+e; });
}
(function(){
  var ps = [];
  for(var i=0;i<CHARTS.length;i++){ ps.push(initOne(CHARTS[i])); }
  Promise.all(ps);
})();
// 权益曲线
(function(){
  var dom = document.getElementById('equity_chart');
  if(!dom) return;
  fetch('/api/sim_settle')
    .then(function(r){ return r.json(); })
    .then(function(d){
      var opt = d.equity_option;
      if(!opt){ dom.innerHTML = "<p style='color:#8b949e'>无结算数据</p>"; return; }
      var inst = echarts.init(dom, null, {renderer:'canvas'});
      inst.setOption(opt);
      chartsInst['__equity__'] = inst;
    })
    .catch(function(e){ dom.innerHTML = "<p style='color:#f85149'>曲线加载失败: "+e+"</p>"; });
})();
window.addEventListener('resize', function(){ for(var k in chartsInst){ chartsInst[k].resize(); } });
</script>
</body></html>"""


def _fmt_signed(v, suffix='%'):
    if v is None:
        return '-'
    return ('%+.2f' % v) + suffix


def _pc(v):
    if v is None:
        return '#8b949e'
    return '#3fb950' if v > 0 else ('#f85149' if v < 0 else '#8b949e')


def _settle_table(title, dist, note=''):
    """通用分布表：名称 | 笔数 | 平均 | 中位 | 胜率 | 盈亏比 | 累计"""
    if not dist:
        return ''
    trs = []
    for k, v in dist.items():
        if not v or not v.get('n'):
            continue
        trs.append(
            "<tr><td class='mono'>" + html_escape(k) + "</td>"
            + "<td class='mono'>" + str(v['n']) + "</td>"
            + "<td class='mono' style='color:" + _pc(v.get('avg')) + "'>" + _fmt_signed(v.get('avg')) + "</td>"
            + "<td class='mono' style='color:" + _pc(v.get('median')) + "'>" + _fmt_signed(v.get('median')) + "</td>"
            + "<td class='mono'>" + (('%.1f%%' % v['wr']) if v.get('wr') is not None else '-') + "</td>"
            + "<td class='mono'>" + (('%.2f' % v['pf']) if v.get('pf') is not None else '-') + "</td>"
            + "<td class='mono' style='color:" + _pc(v.get('cum')) + "'>" + _fmt_signed(v.get('cum')) + "</td></tr>")
    if not trs:
        return ''
    return ("<div class='card'><h3>" + html_escape(title) + "</h3>"
            + ("<p style='color:#8b949e;font-size:11px'>" + note + "</p>" if note else '')
            + "<table><thead><tr><th>分组</th><th>笔数</th><th>平均</th><th>中位</th>"
              "<th>胜率</th><th>盈亏比PF</th><th>累计</th></tr></thead><tbody>"
            + ''.join(trs) + "</tbody></table></div>")


def build_settlement_section(settle):
    """结算区块 HTML（KPI + 曲线容器 + 多维度明细 + 漏斗）"""
    o = settle.get('overall') or {}
    f = settle.get('funnel') or {}
    u = settle.get('unrealized') or {}
    st = settle.get('streak') or {}

    # 覆盖期 / 历史批次 / 剔除后口径（保证"不可直接比较"这段是真实数字）
    by_month = settle.get('by_month') or {}
    months = sorted(by_month.keys())
    period = (months[0] + ' ~ ' + months[-1]) if months else '未知'
    by_reason = settle.get('by_reason') or {}
    legacy_n = (by_reason.get('PAPER_ADJUDICATE') or {}).get('n', 0) or 0
    exleg = '无数据'
    try:
        led = load_ledger()
        ps = [float(t.get('pnl_pct')) for t in led
              if isinstance(t, dict) and str(t.get('status')) == 'CLOSED'
              and str(t.get('exit_reason')) != 'PAPER_ADJUDICATE' and t.get('pnl_pct') is not None]
        if ps:
            s2 = _stats(ps)
            exleg = ('%d 笔 ｜ 平均 %+.2f%% ｜ 胜率 %.1f%% ｜ PF %.2f'
                     % (s2['n'], s2['avg'], s2['wr'], s2['pf'] if s2.get('pf') is not None else 0))
    except Exception:
        pass

    kpis = [
        ('已平仓笔数', str(o.get('n', 0)), '#c9d1d9'),
        ('胜率', ('-' if o.get('wr') is None else '%.1f%%' % o['wr']), '#58a6ff'),
        ('盈亏比 PF', ('-' if o.get('pf') is None else '%.2f' % o['pf']), _pc(o.get('pf') and o['pf'] - 1)),
        ('平均每笔', _fmt_signed(o.get('avg')), _pc(o.get('avg'))),
        ('期望值', _fmt_signed(o.get('expectancy')), _pc(o.get('expectancy'))),
        ('平均盈 / 平均亏', ('-' if o.get('avg_win') is None else '%+.2f%% / %+.2f%%' % (o['avg_win'], o['avg_loss'])), '#bc8cff'),
        ('累计(等权)', _fmt_signed(o.get('cum')), _pc(o.get('cum'))),
        ('累计(复利)', _fmt_signed(o.get('cum_compound')), _pc(o.get('cum_compound'))),
        ('最大回撤(复利)', _fmt_signed(o.get('mdd_c')), '#f85149'),
        ('最好 / 最差', ('-' if o.get('best') is None else '%+.1f%% / %+.1f%%' % (o['best'], o['worst'])), '#d29922'),
        ('最大连盈 / 连亏', str(st.get('max_win', 0)) + ' / ' + str(st.get('max_loss', 0)), '#8b949e'),
        ('未实现浮盈', (_fmt_signed(u.get('sum')) + (" (" + str(u.get('n', 0)) + "笔)" if u.get('n') else '')), _pc(u.get('sum'))),
    ]
    kpi_html = ''.join(
        "<div class='kpi'><div class='kv' style='color:" + c + ";font-size:15px'>" + html_escape(v) + "</div>"
        + "<div class='kl'>" + html_escape(k) + "</div></div>" for k, v, c in kpis)

    # 挂单转化漏斗
    funnel_html = (
        "<div class='card'><h3>挂单转化漏斗（全部 " + str(f.get('total', 0)) + " 笔信号）</h3>"
        "<table><thead><tr><th>结果</th><th>笔数</th><th>占比</th><th>说明</th></tr></thead><tbody>"
        "<tr><td style='color:#3fb950'>已成交并平仓</td><td class='mono'>" + str(f.get('closed', 0)) + "</td>"
        "<td class='mono'>" + (('%.1f%%' % f['fill_rate']) if f.get('fill_rate') is not None else '-') + "</td>"
        "<td style='font-size:11px;color:#8b949e'>回踩限价成交/次日开盘兜底 → 已结算</td></tr>"
        "<tr><td style='color:#d29922'>挂单过期未成交</td><td class='mono'>" + str(f.get('expired', 0)) + "</td>"
        "<td class='mono'>" + (('%.1f%%' % f['expire_rate']) if f.get('expire_rate') is not None else '-') + "</td>"
        "<td style='font-size:11px;color:#8b949e'>未回踩到价 / TTl 到期 / 几何非法撤单</td></tr>"
        "<tr><td style='color:#58a6ff'>当前挂单中</td><td class='mono'>" + str(f.get('pending', 0)) + "</td>"
        "<td class='mono'>-</td><td style='font-size:11px;color:#8b949e'>等待成交</td></tr>"
        "<tr><td style='color:#3fb950'>当前持仓</td><td class='mono'>" + str(f.get('holding', 0)) + "</td>"
        "<td class='mono'>-</td><td style='font-size:11px;color:#8b949e'>未平仓，盈亏未实现</td></tr>"
        "</tbody></table></div>")

    exp = settle.get('expire_reasons') or {}
    exp_html = ''
    if exp:
        rows = ''.join("<tr><td style='font-size:11px'>" + html_escape(k) + "</td><td class='mono'>" + str(v) + "</td></tr>"
                       for k, v in sorted(exp.items(), key=lambda kv: -kv[1]))
        exp_html = ("<div class='card'><h3>过期/未成交原因</h3><table><thead><tr><th>原因</th><th>笔数</th>"
                    "</tr></thead><tbody>" + rows + "</tbody></table></div>")

    tables = (_settle_table('按出场原因结算', settle.get('by_reason'),
                            'SL_HIT=结构止损 ｜ TIME_STOP=时间止损 ｜ TP*=分批止盈 ｜ BE=保本 ｜ SL_GAP=跳空止损 ｜ PAPER_ADJUDICATE=历史批次裁决')
              + _settle_table('按信号组合结算', settle.get('by_combo'),
                              'BUYBACK_STRONG=回购强信号 ｜ HOLDER_INCREASE=股东增持 ｜ EVENT_LEGACY=旧事件腿')
              + _settle_table('按阶段结算', settle.get('by_stage'), 'ACCUM/DOWNTREND=吸筹下跌（策略目标阶段）')
              + _settle_table('按月结算（按信号月）', settle.get('by_month'),
                              '注：exit_date 仅 58/138 条历史记录提供，故按月统一用 signal_date 分组'))

    return ("""
<div class="card" style="border-left:3px solid #bc8cff">
<h2>💰 结算与盈亏统计（等权单笔口径）</h2>
<p style="color:#8b949e;font-size:12px">
口径：每笔权重相同；平均 = 简单平均；累计(等权) = 各笔 pnl% 直接相加（百分点）；累计(复利) = ∏(1+r) 连乘。
结算范围 = 账本中所有 <b>CLOSED</b> 记录（__SC_N__ 笔），未成交的 EXPIRED 不计入盈亏。
</p>
<p style="color:#d29922;font-size:12px;background:rgba(210,153,34,0.08);padding:6px 8px;border-radius:4px">
⚠️ <b>与回测不可直接比较</b>：纸面账本只覆盖 <b>__SC_PERIOD__</b>（__SC_N__ 笔），其中 __SC_LEGACY__ 笔为历史 PAPER_ADJUDICATE 批次；
且纸面按<b>真实回踩限价成交 + R8 几何守卫撤单</b>统计，回测按次日开盘假设成交 —— 两者成交假设不同，样本期也不同。
剔除历史批次后同口径为：__SC_EXLEG__。
</p>
</div>
<div class="kpis">__SC_KPI__</div>
<div class="card"><h3>权益曲线（等权累计 vs 复利净值）</h3>
<div id="equity_chart" style="width:100%;height:300px"></div>
<p style="color:#8b949e;font-size:11px">横轴为平仓序号（非日历时间，因出场日期仅部分记录提供），悬停查看代码/日期/单笔盈亏。</p></div>
__SC_FUNNEL__
__SC_TABLES__
__SC_EXP__
""".replace('__SC_N__', str(o.get('n', 0)))
            .replace('__SC_PERIOD__', period)
            .replace('__SC_LEGACY__', str(legacy_n))
            .replace('__SC_EXLEG__', exleg)
            .replace('__SC_KPI__', kpi_html)
            .replace('__SC_FUNNEL__', funnel_html)
            .replace('__SC_TABLES__', tables)
            .replace('__SC_EXP__', exp_html))


def build_settlement_option(settle):
    """权益曲线 ECharts option"""
    curve = settle.get('curve') or []
    xs = [str(c['i']) for c in curve]
    cum = [c['cum'] for c in curve]
    cump = [c['cum_c'] for c in curve]
    return {
        'animation': False,
        'backgroundColor': '#0a0e14',
        'tooltip': {'trigger': 'axis', 'backgroundColor': 'rgba(19,24,32,0.96)',
                    'borderColor': '#30363d', 'textStyle': {'color': '#c9d1d9', 'fontSize': 11}},
        'legend': {'data': ['等权累计(百分点)', '复利净值(%)'], 'textStyle': {'color': '#8b949e', 'fontSize': 10},
                   'top': 4, 'right': 10},
        'grid': {'left': 56, 'right': 20, 'top': 34, 'bottom': 34},
        'xAxis': {'type': 'category', 'data': xs, 'boundaryGap': False,
                  'axisLine': {'lineStyle': {'color': '#30363d'}},
                  'axisLabel': {'color': '#8b949e', 'fontSize': 9},
                  'splitLine': {'show': False}},
        'yAxis': {'type': 'value', 'scale': True,
                  'axisLine': {'lineStyle': {'color': '#30363d'}},
                  'axisLabel': {'color': '#8b949e', 'fontSize': 9, 'formatter': '{value}%'},
                  'splitLine': {'lineStyle': {'color': 'rgba(48,54,61,0.5)'}}},
        'dataZoom': [{'type': 'inside'}],
        'series': [
            {'name': '等权累计(百分点)', 'type': 'line', 'data': cum, 'smooth': False,
             'showSymbol': False, 'lineStyle': {'color': '#58a6ff', 'width': 1.6},
             'areaStyle': {'color': 'rgba(88,166,255,0.10)'}},
            {'name': '复利净值(%)', 'type': 'line', 'data': cump, 'smooth': False,
             'showSymbol': False, 'lineStyle': {'color': '#3fb950', 'width': 1.6}},
        ],
        '_meta': {'points': len(curve)},
    }


def build_simtrade_page():
    book = load_book()
    s = book['summary']
    rows = book['rows']
    charts = book['charts']

    def pnl_color(v):
        if v is None:
            return '#8b949e'
        return '#3fb950' if v >= 0 else '#f85149'

    def fmt(v, nd=2):
        return '-' if v is None else ('%.' + str(nd) + 'f') % v

    kpi = [
        ('挂单中', s['pending'], '#d29922'),
        ('持仓中', s['holding'], '#3fb950'),
        ('近期平仓', s['closed_recent'], '#8b949e'),
        ('平均盈亏', ('-' if s['avg_pnl'] is None else '%+.2f%%' % s['avg_pnl']), pnl_color(s['avg_pnl'])),
        ('胜率', ('-' if s['win_rate'] is None else '%.1f%%' % s['win_rate']), '#58a6ff'),
        ('最好 / 最差', ('-' if s['best'] is None else '%+.1f%% / %+.1f%%' % (s['best'], s['worst'])), '#bc8cff'),
    ]
    kpi_html = ''.join(
        "<div class='kpi'><div class='kv' style='color:" + c + "'>" + html_escape(str(v)) + "</div>"
        + "<div class='kl'>" + html_escape(k) + "</div></div>" for k, v, c in kpi)

    trs = []
    for r in rows:
        pnl = r['pnl_pct']
        tp_txt = ' → '.join(
            ['TP' + str(i + 1) + ' ' + fmt(v) for i, v in enumerate([r['tp1'], r['tp2'], r['tp3'], r['tp4']]) if v]) or '-'
        sl_txt = ' / '.join(
            ['SL' + str(i + 1) + ' ' + fmt(v) for i, v in enumerate([r['sl1'], r['sl2']]) if v]) or '-'
        anchor = 'c_' + r['symbol'].replace('.', '_')
        trs.append(
            "<tr>"
            + "<td><span style='color:" + r['status_color'] + ";font-weight:bold'>" + html_escape(r['status_text']) + "</span></td>"
            + "<td class='mono'><a href='#" + anchor + "' style='color:#58a6ff'>" + html_escape(r['symbol']) + "</a></td>"
            + "<td>" + html_escape(r['name']) + "</td>"
            + "<td class='mono' style='font-size:11px'>" + html_escape(r['combo']) + "</td>"
            + "<td class='mono'>" + html_escape(r['signal_date']) + "</td>"
            + "<td class='mono'>" + fmt(r['entry']) + "</td>"
            + "<td class='mono' style='color:#58a6ff'>" + fmt(r['mark'])
            + ("<br/><span style='font-size:10px;color:" + pnl_color(r.get('day_chg_pct')) + "'>"
               + ('' if r.get('day_chg_pct') is None else '%+.2f%%' % r['day_chg_pct']) + "</span>"
               if r.get('day_chg_pct') is not None else "") + "</td>"
            + "<td class='mono' style='color:" + pnl_color(pnl) + ";font-weight:bold'>"
            + ('-' if pnl is None else '%+.2f%%' % pnl) + "</td>"
            + "<td class='mono' style='font-size:10px;color:#3fb950'>" + html_escape(tp_txt) + "</td>"
            + "<td class='mono' style='font-size:10px;color:#f85149'>" + html_escape(sl_txt) + "</td>"
            + "<td class='mono' style='font-size:10px;color:#8b949e'>" + html_escape(r['exit_reason'] or '-') + "</td>"
            + "</tr>")
    table_html = ''.join(trs) or "<tr><td colspan='11' style='color:#8b949e'>当前无持仓/挂单</td></tr>"

    details = []
    for r in rows:
        subs = ''.join(
            "<li><b>S" + str(i + 1) + ' ' + html_escape((x or {}).get('name', '')) + "</b> "
            + "<span class='mono' style='color:#8b949e'>" + html_escape(str((x or {}).get('date', ''))) + "</span> — "
            + html_escape(str((x or {}).get('detail', '')) ) + "</li>"
            for i, x in enumerate(r['sub_signals'] or []))
        pnl = r['pnl_pct']
        pnl_txt = '' if pnl is None else ('%+.2f%%' % pnl)
        details.append(
            "<div class='card' id='" + 'c_' + r['symbol'].replace('.', '_') + "'>"
            + "<h3 style='margin:0 0 6px'><span style='color:" + r['status_color'] + "'>"
            + html_escape(r['status_text']) + "</span> <span class='mono'>" + html_escape(r['symbol']) + "</span> "
            + html_escape(r['name']) + " <span class='mono' style='color:" + pnl_color(pnl) + ";font-size:13px'>"
            + pnl_txt + "</span></h3>"
            + "<p style='color:#c9d1d9;font-size:12px;margin:4px 0'>" + _reason_text(r) + "</p>"
            + "<p style='color:#8b949e;font-size:11px;margin:4px 0'><b>入场逻辑</b>：" + html_escape(r['trigger'] or '-') + "</p>"
            + "<p style='color:#8b949e;font-size:11px;margin:4px 0'><b>TP/SL 锚点依据</b>：" + html_escape(r['anchor_note'] or '-') + "</p>"
            + "<ul style='margin:6px 0 0 16px;padding:0;font-size:11px;color:#a5b1c2'>"
            + (subs or '<li>无子信号链</li>') + "</ul></div>")

    chart_divs = ''.join(
        "<div class='card'><div id='chart_" + sym.replace('.', '_') + "' class='chartbox'></div>"
        + "<p class='meta' id='meta_" + sym.replace('.', '_') + "'>加载中…</p></div>"
        for sym in charts) or ("<div class='card'><p style='color:#8b949e'>当前无持仓/挂单，无需绘图"
                               "（不做无关标的拉取，避免反爬）</p></div>")

    out = PAGE_SHELL
    out = out.replace('__KPI__', kpi_html)
    out = out.replace('__TABLE__', table_html)
    out = out.replace('__CHARTS__', chart_divs)
    out = out.replace('__DETAILS__', ''.join(details))
    out = out.replace('__CHARTS_JS__', json.dumps(charts, ensure_ascii=False))
    out = out.replace('__LEDGER_MTIME__', html_escape(s['ledger_mtime']))
    out = out.replace('__GENTIME__', html_escape(s['generated_at']))
    # 结算区块
    try:
        settle = load_settlement()
        sc_html = build_settlement_section(settle)
    except Exception as _e:
        sc_html = ("<div class='card'><h2>💰 结算与盈亏统计</h2>"
                   "<p style='color:#f85149'>结算计算失败: " + html_escape(str(_e)) + "</p></div>")
    out = out.replace('__SETTLE__', sc_html)
    return out


if __name__ == '__main__':
    b = load_book()
    print('summary:', json.dumps(b['summary'], ensure_ascii=False))
    print('rows:', len(b['rows']), 'charts:', b['charts'])
    for sym in b['charts'][:2]:
        opt = build_chart_option(sym)
        print(sym, '->', opt.get('_meta') or opt.get('error'))
