#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
VCPulse 訊號日誌（前瞻追蹤）

做什麼
- 讀取正式收盤的 screening.json，把雷達「當天真的發出」的訊號記下來，
  連同當下的標註（RS、趨勢模板、停損距離、量能確認、壓縮程度、大盤環境）。
- 之後每次執行，替還沒追蹤完的訊號補上 5／10／20 個交易日後的報酬，
  以及同期大盤報酬（算超額報酬）、20 日內是否收盤跌破停損價。

和 backtest.py 的差別
- backtest.py 是「用今天的程式重播過去」，有倖存者偏差。
- 這裡只記錄真的發生過的訊號，不會事後修改，累積越久越可信。

重跑安全
- 同一筆訊號（市場＋代號＋訊號種類＋訊號日）只會記一次。
- 同一檔、同一種訊號在 14 個日曆日內不重複記（避免連續幾天都算一次）。
- 報酬每次都從價格資料重新計算，漏跑幾天也會自動補上。

用法
    python signal_journal.py                       # 記錄＋更新
    python signal_journal.py --no-fetch            # 只記錄新訊號，不抓價格
"""
import argparse
import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
SCREENING = ROOT / "screening.json"
JOURNAL = ROOT / "data" / "signal_journal.json"

HORIZONS = (5, 10, 20)
TRACK_DAYS = max(HORIZONS)
DEDUP_DAYS = 14
BENCH = {"TW": "^TWII", "US": "^GSPC"}

SIGNALS = {
    "breakout": "🟢 突破 Pivot",
    "squeeze_fire": "💥 Squeeze 釋放",
    "hot": "🔥 高關注",
}


def num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def detect_signals(row):
    out = []
    if row.get("type") == "breakout" or row.get("breakout_days") == 0:
        out.append("breakout")
    if row.get("squeeze_fire") and row.get("squeeze_fire_days") == 0:
        out.append("squeeze_fire")
    if row.get("pulse_signal") == "hot":
        out.append("hot")
    return out


def yf_ticker(rec):
    if rec["market"] == "TW":
        return rec["symbol"] + (".TWO" if str(rec.get("exchange", "")).upper() in ("TPEX", "OTC") else ".TW")
    return rec["symbol"].replace(".", "-")


def load_journal():
    if JOURNAL.exists():
        return json.loads(JOURNAL.read_text(encoding="utf-8"))
    return {"version": 1, "records": []}


def record_new(journal, screening):
    recs = journal["records"]
    keys = {r["id"] for r in recs}
    regime = screening.get("market_regime") or {}
    added = 0
    for row in screening.get("official_results") or []:
        market, sym, d = row.get("market"), row.get("symbol"), row.get("data_date")
        last = num(row.get("last"))
        if not (market and sym and d and last):
            continue
        for sig in detect_signals(row):
            rid = f"{market}|{sym}|{sig}|{d}"
            if rid in keys:
                continue
            dd = date.fromisoformat(d)
            dup = any(r["market"] == market and r["symbol"] == sym and r["signal"] == sig
                      and abs((date.fromisoformat(r["date"]) - dd).days) < DEDUP_DAYS for r in recs)
            if dup:
                continue
            stop = num(row.get("stop_price"))
            reg = regime.get(market) or {}
            recs.append({
                "id": rid, "date": d, "market": market, "symbol": sym,
                "name": row.get("name", ""), "exchange": row.get("exchange", ""),
                "industry": row.get("industry", ""),
                "signal": sig, "entry": last,
                "tags": {
                    "score": row.get("score"),
                    "pulse": row.get("pulse_signal"),
                    "quality_good": bool(row.get("structure_quality_good")),
                    "rs": row.get("rs_rating"),
                    "tt": row.get("tt_count"),
                    "vol_ratio": num(row.get("breakout_vol_ratio")),
                    "stop": stop,
                    "stop_dist_pct": round((last - stop) / last * 100, 2) if stop and stop < last else None,
                    "squeeze": row.get("squeeze_level"),
                    "momentum": row.get("momentum_dir"),
                    "market_above_ma50": reg.get("above"),
                },
                "outcome": {"days": 0, "done": False},
            })
            keys.add(rid)
            added += 1
    return added


def fetch_closes(tickers, start):
    import yfinance as yf
    out = {}
    tickers = sorted(set(tickers))
    for i in range(0, len(tickers), 80):
        chunk = tickers[i:i + 80]
        try:
            df = yf.download(chunk, start=start, interval="1d", auto_adjust=True,
                             progress=False, threads=True, group_by="ticker")
        except Exception as e:  # noqa: BLE001
            print(f"  下載失敗（{chunk[0]}…）：{e}")
            continue
        for t in chunk:
            try:
                s = (df[t]["Close"] if len(chunk) > 1 else df["Close"]).dropna()
                if hasattr(s, "columns"):
                    s = s.iloc[:, 0]
                out[t] = {k.strftime("%Y-%m-%d"): float(v) for k, v in s.items()}
            except Exception:  # noqa: BLE001
                pass
    return out


def update_outcomes(journal):
    open_recs = [r for r in journal["records"] if not r["outcome"].get("done")]
    if not open_recs:
        return 0
    start = (min(date.fromisoformat(r["date"]) for r in open_recs) - timedelta(days=10)).isoformat()
    tickers = [yf_ticker(r) for r in open_recs] + list(BENCH.values())
    closes = fetch_closes(tickers, start)
    updated = 0
    for r in open_recs:
        px = closes.get(yf_ticker(r))
        bx = closes.get(BENCH[r["market"]]) or {}
        if not px:
            continue
        # 自動還原價可能和訊號當天的價格尺度不同（除權息），用訊號日當天的還原收盤當基準
        base = px.get(r["date"])
        after = [(d, c) for d, c in sorted(px.items()) if d > r["date"]]
        if base is None or not after:
            continue
        bbase = bx.get(r["date"])
        o = {"days": len(after), "done": len(after) >= TRACK_DAYS}
        window = after[:TRACK_DAYS]
        for h in HORIZONS:
            if len(after) >= h:
                d_h, c_h = after[h - 1]
                ret = (c_h / base - 1) * 100
                o[f"r{h}"] = round(ret, 2)
                b_h = bx.get(d_h)
                if bbase and b_h:
                    o[f"x{h}"] = round(ret - (b_h / bbase - 1) * 100, 2)
        rets = [(c / base - 1) * 100 for _, c in window]
        o["max_gain"] = round(max(rets), 2)
        o["max_dd"] = round(min(rets), 2)
        o["last_ret"] = round(rets[-1], 2)
        sd = r["tags"].get("stop_dist_pct")
        if sd:
            hit = next((i + 1 for i, v in enumerate(rets) if v <= -sd), None)
            o["stop_hit_day"] = hit
        r["outcome"] = o
        updated += 1
    return updated


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args()
    if not SCREENING.exists():
        sys.exit("找不到 screening.json")
    screening = json.loads(SCREENING.read_text(encoding="utf-8"))
    journal = load_journal()
    added = record_new(journal, screening)
    updated = 0 if a.no_fetch else update_outcomes(journal)
    journal["records"].sort(key=lambda r: (r["date"], r["market"], r["symbol"], r["signal"]), reverse=True)
    journal["updated_at"] = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d %H:%M")
    journal["signal_labels"] = SIGNALS
    journal["horizons"] = list(HORIZONS)
    JOURNAL.parent.mkdir(exist_ok=True)
    JOURNAL.write_text(json.dumps(journal, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"新增 {added} 筆訊號；更新 {updated} 筆追蹤；目前共 {len(journal['records'])} 筆。")


if __name__ == "__main__":
    main()
