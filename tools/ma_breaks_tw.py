"""VCPulse 均線雷達：把「今日突破均線」名單存成 data/ma_breaks_TW.json
計算規則與網站 ma-radar.js 的 calc()（MA 模式）完全相同：
  突破＝昨收在均線下方（含等於）、現價在均線上方（K 棒今天穿過去）
預設均線 MA20／MA60／MA240、近 20 日平均成交值 ≥ 3000 萬（同網站預設）。
給看盤小螢幕等外部裝置直接讀取，網站本身不使用這個檔。
--official：盤後模式，只用正式收盤價（最後一根＝今天收盤、前一根＝昨收），不讀盤中行情；
            由晚上的正式收盤掃描產生 data/ma_breaks_TW_close.json。"""
import argparse, json, datetime

def prev_weekday(ds):
    try:
        t = datetime.date.fromisoformat(ds)
    except Exception:
        return ''
    t -= datetime.timedelta(days=1)
    while t.weekday() >= 5:
        t -= datetime.timedelta(days=1)
    return t.isoformat()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--closes', default='data/ma_closes_TW.json')
    ap.add_argument('--quotes', default='data/live_quotes_all_tw.json')
    ap.add_argument('--radar', default='data/live_quotes_tw.json')
    ap.add_argument('--output', default='data/ma_breaks_TW.json')
    ap.add_argument('--periods', default='20,60,240')
    ap.add_argument('--min-av', type=float, default=3000)
    ap.add_argument('--official', action='store_true')
    a = ap.parse_args()
    periods = [int(x) for x in a.periods.split(',')]

    closes = json.load(open(a.closes, encoding='utf-8'))
    cdate = closes.get('data_date', '')
    qmap, qtime = {}, ''
    try:
        if a.official:
            raise RuntimeError('official mode: no intraday quotes')
        q = json.load(open(a.quotes, encoding='utf-8'))
        qdate = (q.get('data_dates') or [''])[-1]
        qtime = q.get('latest_quote_time') or ''
        for sym, v in (q.get('quotes') or {}).items():
            if isinstance(v, list):
                qmap[sym] = {'price': v[0], 'prev_close': v[1], 'high': v[2] if len(v) > 2 else None, 'low': v[3] if len(v) > 3 else None, 'data_date': qdate}
            elif v:
                qmap[sym] = v
    except Exception:
        pass
    try:  # 雷達行情檔補缺
        if a.official:
            raise RuntimeError('official mode')
        r = json.load(open(a.radar, encoding='utf-8'))
        for sym, v in (r.get('quotes') or {}).items():
            if v and (sym not in qmap or qmap[sym].get('price') is None):
                qmap[sym] = v
        qtime = qtime or r.get('latest_quote_time') or ''
    except Exception:
        pass

    near = lambda x, y: abs(x - y) / y < 0.0005
    out = []
    for sym, it in (closes.get('symbols') or {}).items():
        if a.min_av > 0 and not (it.get('av') is not None and float(it['av']) >= a.min_av):
            continue
        q = qmap.get(sym)
        c = it.get('c') or []
        L = len(c)
        if q and q.get('price') and q.get('prev_close'):
            price, prev = float(q['price']), float(q['prev_close'])
            if L and near(c[-1], prev):
                pc = c
            elif L >= 2 and near(c[-2], prev):
                pc = c[:-1]
            elif q.get('data_date') and cdate and cdate < prev_weekday(q['data_date']):
                pc = c + [prev]          # 均線檔缺昨收：用行情昨收補一根（同網站）
            else:
                pc = c
        else:
            if L < 3:
                continue
            price, prev, pc = c[-1], c[-2], c[:-1]
        P = len(pc)
        broke = []
        for N in periods:
            if P < N:
                continue
            s = sum(pc[P - N + 1:P])
            now_ma = (s + price) / N
            prev_ma = (s + pc[P - N]) / N
            if not (pc[P - 1] > prev_ma) and price > now_ma:
                broke.append(N)
        if broke:
            out.append({'c': sym, 'n': it.get('name', ''), 'p': price, 'pct': round((price / prev - 1) * 100, 2) if prev else 0,
                        'ma': broke, 'ind': it.get('ind', '')})
    out.sort(key=lambda x: -x['pct'])
    if a.official:
        qtime = '收盤'
    res = {'version': 1, 'market': 'TW', 'mode': 'official' if a.official else 'intraday', 'rule': 'MA break: prev close <= MA and price > MA (same as ma-radar.js)',
           'periods': periods, 'min_av': a.min_av, 'quote_time': qtime[:5], 'closes_date': cdate,
           'generated_at': datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S'), 'count': len(out), 'list': out}
    json.dump(res, open(a.output, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
    print(f'MA breaks: {len(out)} -> {a.output}')

if __name__ == '__main__':
    main()
