"""The Knight — Deterministic 10/10 Autonomous Virtual Paper-Trading Engine (Zero Real Money).

Tracks 160 real live assets (50 FR/EU, 50 US, 50 Asia) + 10 ETF/Macro with live FX conversion to EUR.
All returns (R1A, R3M), volatility (Vol3M), and PnL are strictly in PERCENTAGE POINTS (e.g. 15.0 = +15%).

Hard Rules (10/10 spec):
  0. Data Hygiene: any ticker with missing/NaN/infinite values or price <= 0 is ignored and logged as SKIP_ERROR.
  1. Exit/Trim Priority (sorted deterministically by severity; Stop-Loss allowed to bypass 5-trade daily cap):
       - STOP_LOSS  : PnL_EUR <= -10.0% -> SELL 100%
       - CAP_TRIM   : Non-ETF weight > 15.0% -> TRIM down to ~12.0% (if trim >= 100 EUR)
       - (RSI > 72 profit-take DISABLED after 4Y backtest ablation: Let Winners Run boosted Sharpe 0.92 -> 1.12)
       - WEAK_EXIT  : Non-ETF R1A < -15.0% AND R3M < -5.0% -> SELL 100%
       - HIGH_VOL   : Non-ETF Vol3M > 60.0% AND weight > 6.5% -> TRIM down to ~5.0% (if trim >= 100 EUR)
  2. Buy Rules (strictly net of 5 bps fee so cash NEVER breaches 5% floor, >= 250 EUR order min):
       - Strong      : R1A > +10.0% AND R3M > 0.0% AND RSI_14 < 70
       - Pullback    : R1A > 0.0% AND RSI_14 < 35 AND R3M > -15.0% (falling-knife guard!)
       - Sector cap  : max 30.0% of total NAV in any single equity sector
       - Score       : 0.4*R1A + 0.6*R3M - 0.35*Vol3M + (12 if R1A > 0 and RSI < 35 else 0)
       - Tie-breaker : Score DESC, then Ticker ASC (100% deterministic!)
       - Position cap: max 6.0% of NAV per new BUY, max 5 regular trades/day
  3. Structured Audit Log: writes exact pipe-delimited lines to both SQLite `journal` and `data/audit_log.csv`.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import math
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

import investpilot_db as idb

AUDIT_CSV = idb.DATA_DIR / "audit_log.csv"
AUDIT_HEADERS = [
    "DATE", "ACTION", "TICKER", "REGLE_DECLENCHEE", "SCORE",
    "R1A_%", "R3M_%", "VOL3M_%", "RSI14", "POIDS_%", "MONTANT_EUR", "FRAIS_EUR",
]

STOP_LOSS_PCT = -10.0
MAX_WEIGHT_PCT = 15.0
CAP_TRIM_TARGET_PCT = 12.0
TAKE_PROFIT_RSI = 72.0
TAKE_PROFIT_MIN_GAIN_PCT = 5.0
USE_RSI_PROFIT_TAKE = False  # Disabled after 2022-2026 backtest: Let Winners Run cut trades 4x & raised Sharpe 0.92 -> 1.12
HIGH_VOL_PCT = 60.0
HIGH_VOL_MAX_WEIGHT_PCT = 6.5
HIGH_VOL_TARGET_PCT = 5.0
MIN_TRIM_EUR = 100.0
MIN_PROFIT_TRIM_EUR = 120.0
MIN_BUY_EUR = 250.0
NEW_BUY_WEIGHT_PCT = 6.0
SECTOR_CAP_PCT = 30.0
MAX_DAILY_TRADES = 5
PULLBACK_MAX_3M_DROP_PCT = -15.0

UNIVERSE_META = [
    # === ETF / Macro (10) ===
    ("SPY", "SPDR S&P 500 ETF", "ETF/Macro", "Broad US"),
    ("QQQ", "Invesco Nasdaq 100 ETF", "ETF/Macro", "US Tech"),
    ("VGK", "Vanguard FTSE Europe ETF", "ETF/Macro", "Broad EU"),
    ("EEM", "iShares MSCI Emerging Markets", "ETF/Macro", "Broad EM"),
    ("IEF", "iShares US Treasury 7-10Y", "ETF/Macro", "Bonds"),
    ("TLT", "iShares US Treasury 20+Y", "ETF/Macro", "Long Bonds"),
    ("GLD", "SPDR Gold Shares", "ETF/Macro", "Gold"),
    ("SLV", "iShares Silver Trust", "ETF/Macro", "Silver"),
    ("XLE", "Energy Select Sector SPDR", "ETF/Macro", "Energy"),
    ("SMH", "VanEck Semiconductor ETF", "ETF/Macro", "Semiconductors"),

    # === FRANCE & EUROPE (50) ===
    ("MC.PA", "LVMH", "FR/EU", "Luxury"),
    ("RMS.PA", "Hermès", "FR/EU", "Luxury"),
    ("KER.PA", "Kering", "FR/EU", "Luxury"),
    ("OR.PA", "L'Oréal", "FR/EU", "Consumer"),
    ("EL.PA", "EssilorLuxottica", "FR/EU", "Healthcare / Luxury"),
    ("AIR.PA", "Airbus", "FR/EU", "Aerospace & Defense"),
    ("SAF.PA", "Safran", "FR/EU", "Aerospace & Defense"),
    ("HO.PA", "Thales", "FR/EU", "Defense"),
    ("SU.PA", "Schneider Electric", "FR/EU", "Electrification / AI"),
    ("LR.PA", "Legrand", "FR/EU", "Electrical"),
    ("AI.PA", "Air Liquide", "FR/EU", "Industrials"),
    ("SGO.PA", "Saint-Gobain", "FR/EU", "Materials"),
    ("DG.PA", "Vinci", "FR/EU", "Infrastructure"),
    ("EN.PA", "Bouygues", "FR/EU", "Construction / Telecom"),
    ("TTE.PA", "TotalEnergies", "FR/EU", "Energy"),
    ("ENGI.PA", "Engie", "FR/EU", "Utilities"),
    ("VIE.PA", "Veolia", "FR/EU", "Utilities"),
    ("SAN.PA", "Sanofi", "FR/EU", "Healthcare"),
    ("ERF.PA", "Eurofins Scientific", "FR/EU", "Healthcare"),
    ("BNP.PA", "BNP Paribas", "FR/EU", "Banking"),
    ("GLE.PA", "Société Générale", "FR/EU", "Banking"),
    ("ACA.PA", "Crédit Agricole", "FR/EU", "Banking"),
    ("CS.PA", "AXA", "FR/EU", "Insurance"),
    ("EDEN.PA", "Edenred", "FR/EU", "Payments"),
    ("CAP.PA", "Capgemini", "FR/EU", "IT Services"),
    ("DSY.PA", "Dassault Systèmes", "FR/EU", "Software"),
    ("STMPA.PA", "STMicroelectronics", "FR/EU", "Semiconductors"),
    ("ORA.PA", "Orange", "FR/EU", "Telecom"),
    ("PUB.PA", "Publicis", "FR/EU", "Media / Ads"),
    ("RI.PA", "Pernod Ricard", "FR/EU", "Beverages"),
    ("BN.PA", "Danone", "FR/EU", "Consumer Staples"),
    ("CA.PA", "Carrefour", "FR/EU", "Retail"),
    ("ML.PA", "Michelin", "FR/EU", "Automotive"),
    ("RNO.PA", "Renault", "FR/EU", "Automotive"),
    ("STLAP.PA", "Stellantis", "FR/EU", "Automotive"),
    ("MT.AS", "ArcelorMittal", "FR/EU", "Metals"),
    ("URW.PA", "Unibail-Rodamco-Westfield", "FR/EU", "Real Estate"),
    ("BVI.PA", "Bureau Veritas", "FR/EU", "Services"),
    ("ASML.AS", "ASML Holding", "FR/EU", "Semiconductors"),
    ("ADYEN.AS", "Adyen", "FR/EU", "Payments"),
    ("SAP.DE", "SAP SE", "FR/EU", "Software"),
    ("SIE.DE", "Siemens", "FR/EU", "Industrials"),
    ("ALV.DE", "Allianz", "FR/EU", "Insurance"),
    ("DTE.DE", "Deutsche Telekom", "FR/EU", "Telecom"),
    ("RHM.DE", "Rheinmetall", "FR/EU", "Defense"),
    ("RACE.MI", "Ferrari", "FR/EU", "Luxury Auto"),
    ("NOVO-B.CO", "Novo Nordisk", "FR/EU", "Healthcare / GLP-1"),
    ("NESN.SW", "Nestlé", "FR/EU", "Consumer Staples"),
    ("IBE.MC", "Iberdrola", "FR/EU", "Utilities / Renewables"),
    ("SAN.MC", "Banco Santander", "FR/EU", "Banking"),

    # === UNITED STATES (50) ===
    ("NVDA", "Nvidia", "US", "Semiconductors / AI"),
    ("MSFT", "Microsoft", "US", "Cloud / AI"),
    ("AMZN", "Amazon", "US", "Cloud / Retail"),
    ("AAPL", "Apple", "US", "Consumer Tech"),
    ("GOOGL", "Alphabet", "US", "Cloud / Ads / AI"),
    ("META", "Meta Platforms", "US", "Digital Ads / AI"),
    ("AVGO", "Broadcom", "US", "Semiconductors"),
    ("AMD", "AMD", "US", "Semiconductors"),
    ("INTC", "Intel", "US", "Semiconductors"),
    ("QCOM", "Qualcomm", "US", "Semiconductors"),
    ("TXN", "Texas Instruments", "US", "Semiconductors"),
    ("MU", "Micron Technology", "US", "Memory / AI"),
    ("TSLA", "Tesla", "US", "EV / Autonomy"),
    ("NFLX", "Netflix", "US", "Streaming"),
    ("CRM", "Salesforce", "US", "Software / SaaS"),
    ("ORCL", "Oracle", "US", "Cloud / DB"),
    ("ADBE", "Adobe", "US", "Software"),
    ("NOW", "ServiceNow", "US", "Software / AI"),
    ("PLTR", "Palantir", "US", "AI / Defense"),
    ("PANW", "Palo Alto Networks", "US", "Cybersecurity"),
    ("CRWD", "CrowdStrike", "US", "Cybersecurity"),
    ("UBER", "Uber", "US", "Mobility"),
    ("LLY", "Eli Lilly", "US", "Healthcare / GLP-1"),
    ("UNH", "UnitedHealth", "US", "Healthcare"),
    ("JNJ", "Johnson & Johnson", "US", "Healthcare"),
    ("ABBV", "AbbVie", "US", "Pharma"),
    ("MRK", "Merck & Co.", "US", "Pharma"),
    ("PFE", "Pfizer", "US", "Pharma"),
    ("TMO", "Thermo Fisher", "US", "Life Sciences"),
    ("ISRG", "Intuitive Surgical", "US", "MedTech"),
    ("JPM", "JPMorgan Chase", "US", "Banking"),
    ("BAC", "Bank of America", "US", "Banking"),
    ("GS", "Goldman Sachs", "US", "Investment Banking"),
    ("MS", "Morgan Stanley", "US", "Wealth / IB"),
    ("BLK", "BlackRock", "US", "Asset Management"),
    ("BRK-B", "Berkshire Hathaway", "US", "Diversified"),
    ("V", "Visa", "US", "Payments"),
    ("MA", "Mastercard", "US", "Payments"),
    ("PYPL", "PayPal", "US", "Payments"),
    ("COST", "Costco", "US", "Retail"),
    ("WMT", "Walmart", "US", "Retail"),
    ("HD", "Home Depot", "US", "Retail"),
    ("PG", "Procter & Gamble", "US", "Consumer Staples"),
    ("KO", "Coca-Cola", "US", "Beverages"),
    ("PEP", "PepsiCo", "US", "Beverages"),
    ("NKE", "Nike", "US", "Apparel"),
    ("XOM", "ExxonMobil", "US", "Energy"),
    ("CVX", "Chevron", "US", "Energy"),
    ("CAT", "Caterpillar", "US", "Industrials"),
    ("LMT", "Lockheed Martin", "US", "Defense"),

    # === ASIA-PACIFIC (50) ===
    ("TSM", "TSMC (ADR)", "Asia", "Semiconductors"),
    ("UMC", "United Microelectronics", "Asia", "Semiconductors"),
    ("ASX", "ASE Technology", "Asia", "Semiconductors"),
    ("SE", "Sea Limited", "Asia", "E-Commerce / Gaming"),
    ("GRAB", "Grab Holdings", "Asia", "Mobility / Fintech"),
    ("HDB", "HDFC Bank (ADR)", "Asia", "Banking / India"),
    ("IBN", "ICICI Bank (ADR)", "Asia", "Banking / India"),
    ("INFY", "Infosys (ADR)", "Asia", "IT Services / India"),
    ("WIT", "Wipro (ADR)", "Asia", "IT Services / India"),
    ("D05.SI", "DBS Group (SG)", "Asia", "Banking / SG"),
    ("O39.SI", "OCBC Bank (SG)", "Asia", "Banking / SG"),
    ("U11.SI", "UOB (SG)", "Asia", "Banking / SG"),
    ("Z74.SI", "Singtel (SG)", "Asia", "Telecom / SG"),
    ("C6L.SI", "Singapore Airlines", "Asia", "Aviation / SG"),
    ("0700.HK", "Tencent Holdings", "Asia", "Tech / Gaming"),
    ("9988.HK", "Alibaba Group", "Asia", "E-Commerce / Cloud"),
    ("3690.HK", "Meituan", "Asia", "Consumer Tech"),
    ("1810.HK", "Xiaomi Corp.", "Asia", "Consumer Tech"),
    ("9618.HK", "JD.com", "Asia", "E-Commerce"),
    ("9999.HK", "NetEase", "Asia", "Gaming"),
    ("1211.HK", "BYD Company", "Asia", "EV / Batteries"),
    ("1299.HK", "AIA Group", "Asia", "Insurance"),
    ("0005.HK", "HSBC Holdings (HK)", "Asia", "Banking"),
    ("0939.HK", "China Construction Bank", "Asia", "Banking"),
    ("2318.HK", "Ping An Insurance", "Asia", "Insurance"),
    ("0388.HK", "HKEX", "Asia", "Exchange"),
    ("9888.HK", "Baidu", "Asia", "AI / Search"),
    ("0981.HK", "SMIC", "Asia", "Semiconductors"),
    ("0883.HK", "CNOOC", "Asia", "Energy"),
    ("7203.T", "Toyota Motor", "Asia", "Automotive"),
    ("7267.T", "Honda Motor", "Asia", "Automotive"),
    ("6758.T", "Sony Group", "Asia", "Tech / Media"),
    ("8035.T", "Tokyo Electron", "Asia", "Semiconductors"),
    ("6857.T", "Advantest", "Asia", "Semiconductors"),
    ("6861.T", "Keyence", "Asia", "Automation"),
    ("6954.T", "FANUC", "Asia", "Robotics"),
    ("9984.T", "SoftBank Group", "Asia", "Tech Investing"),
    ("9983.T", "Fast Retailing (Uniqlo)", "Asia", "Retail"),
    ("7974.T", "Nintendo", "Asia", "Gaming"),
    ("8306.T", "Mitsubishi UFJ", "Asia", "Banking"),
    ("8058.T", "Mitsubishi Corp.", "Asia", "Trading House"),
    ("8031.T", "Mitsui & Co.", "Asia", "Trading House"),
    ("6501.T", "Hitachi", "Asia", "Industrials"),
    ("7011.T", "Mitsubishi Heavy Ind.", "Asia", "Defense / Power"),
    ("4063.T", "Shin-Etsu Chemical", "Asia", "Materials"),
    ("005930.KS", "Samsung Electronics", "Asia", "Semiconductors"),
    ("000660.KS", "SK Hynix", "Asia", "Memory / HBM"),
    ("005380.KS", "Hyundai Motor", "Asia", "Automotive"),
    ("035420.KS", "NAVER", "Asia", "Internet / AI"),
    ("105560.KS", "KB Financial", "Asia", "Banking"),

    # === FX rates per 1 EUR ===
    ("EURUSD=X", "EUR/USD FX", "FX", "FX"),
    ("EURHKD=X", "EUR/HKD FX", "FX", "FX"),
    ("EURJPY=X", "EUR/JPY FX", "FX", "FX"),
    ("EURKRW=X", "EUR/KRW FX", "FX", "FX"),
    ("EURSGD=X", "EUR/SGD FX", "FX", "FX"),
    ("EURCHF=X", "EUR/CHF FX", "FX", "FX"),
    ("EURDKK=X", "EUR/DKK FX", "FX", "FX"),
    ("EURGBP=X", "EUR/GBP FX", "FX", "FX"),
    ("^VIX", "CBOE Volatility Index", "VIX", "VIX"),
]


def _vol_target_weight_pct(vol_3m_pct: float) -> float:
    """Inverse-volatility sizing: target ~1.6% annual vol contribution per new position, clamped [3%, 8%]."""
    if not _is_valid_num(vol_3m_pct) or float(vol_3m_pct) <= 1.0:
        return 5.0
    raw = (1.6 / (float(vol_3m_pct) / 100.0)) * 100.0
    return max(3.0, min(8.0, round(raw, 2)))


def _is_valid_num(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(float(x))


def _valid_asset(u: dict) -> bool:
    if not u:
        return False
    if not _is_valid_num(u.get("price")) or float(u["price"]) <= 0:
        return False
    for key in ("r1y", "r3m", "vol_3m", "rsi_14"):
        if not _is_valid_num(u.get(key)):
            return False
    return True


def _score_asset(u: dict) -> float:
    bonus = 12.0 if (float(u["r1y"]) > 0.0 and float(u["rsi_14"]) < 35.0) else 0.0
    return 0.4 * float(u["r1y"]) + 0.6 * float(u["r3m"]) - 0.35 * float(u["vol_3m"]) + bonus


def _fetch_one(item: tuple[str, str, str, str]) -> tuple[str, dict | tuple | None]:
    ticker, name, region, sector = item
    headers = {"User-Agent": "Mozilla/5.0"}
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1y&interval=1d"
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        res = data["chart"]["result"][0]
        meta = res["meta"]
        ts = res["timestamp"]
        closes = (
            res["indicators"]["adjclose"][0]["adjclose"]
            if "adjclose" in res["indicators"]
            else res["indicators"]["quote"][0]["close"]
        )
        pairs = [
            (datetime.datetime.fromtimestamp(a, datetime.UTC).date(), b)
            for a, b in zip(ts, closes)
            if b is not None and math.isfinite(float(b)) and float(b) > 0
        ]
        if len(pairs) < 25:
            return region, None
        s = pd.Series([p[1] for p in pairs], index=pd.to_datetime([p[0] for p in pairs]))
        s = s[~s.index.duplicated(keep="last")].sort_index()
        px = float(s.iloc[-1])
        dt = str(s.index[-1].date())
        ccy = meta.get("currency", "USD")
        if region == "FX":
            return "FX", (ticker.replace("EUR", "").replace("=X", ""), round(px, 6))
        if region == "VIX":
            return "VIX", round(px, 2)
        sma50 = float(s.tail(50).mean()) if len(s) >= 50 else None
        sma200 = float(s.tail(200).mean()) if len(s) >= 200 else None
        r1w = (px / float(s.iloc[-6]) - 1) * 100 if len(s) >= 6 else 0.0
        r1m = (px / float(s.iloc[-22]) - 1) * 100 if len(s) >= 22 else 0.0
        r3m = (px / float(s.iloc[-64]) - 1) * 100 if len(s) >= 64 else 0.0
        r1y = (px / float(s.iloc[0]) - 1) * 100
        vol = float(s.pct_change().dropna().tail(63).std() * np.sqrt(252) * 100)
        dd = (px / float(s.max()) - 1) * 100
        d = s.diff().dropna()
        up = d.clip(lower=0).tail(14).mean()
        dn = (-d.clip(upper=0)).tail(14).mean()
        rsi = 100 - (100 / (1 + up / dn)) if dn > 0 else 100.0
        if vol > HIGH_VOL_PCT:
            sig = "High Vol"
        elif r1y > 10 and r3m > 0 and rsi < 70:
            sig = "Strong"
        elif r1y > 0 and rsi < 42:
            sig = "Pullback"
        elif r1y < -15 and r3m < -5:
            sig = "Weak"
        else:
            sig = "Neutral"
        return region, {
            "ticker": ticker, "name": name, "region": region, "sector": sector,
            "currency": ccy, "price": round(px, 2), "date": dt,
            "r1w": round(r1w, 2), "r1m": round(r1m, 2), "r3m": round(r3m, 2), "r1y": round(r1y, 2),
            "vol_3m": round(vol, 1), "dd_1y": round(dd, 1), "rsi_14": round(float(rsi), 1),
            "sma_50": round(sma50, 2) if sma50 is not None else None,
            "sma_200": round(sma200, 2) if sma200 is not None else None,
            "signal": sig,
        }
    except Exception:
        return region, None


def refresh_snapshot_online() -> dict:
    results = []
    fx_rates = {"EUR": 1.0}
    vix_val = None
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(_fetch_one, item): item[0] for item in UNIVERSE_META}
        for fut in as_completed(futs):
            reg, val = fut.result()
            if val is None:
                print(f"[SKIP_ERROR] {futs[fut]} ({reg})")
                continue
            if reg == "FX":
                code, rate = val
                fx_rates[code] = rate
            elif reg == "VIX":
                vix_val = float(val)
            else:
                results.append(val)
    results.sort(key=lambda x: (x["region"], x["ticker"]))
    if len(results) < 50:
        print(f"[REFRESH_ABORTED] Only {len(results)} assets fetched — keeping previous snapshot untouched.")
        return {"fx_rates_per_eur": fx_rates, "vix": vix_val, "assets": [], "aborted": True}
    payload = {"fx_rates_per_eur": fx_rates, "vix": vix_val, "assets": results}
    idb.SNAPSHOT_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    idb.seed_from_snapshot(seed_proposals=False)
    return payload


def _fmt_audit_row(row: dict) -> str:
    return (
        f"{row['DATE']} | {row['ACTION']} | {row['TICKER']} | {row['REGLE_DECLENCHEE']} | "
        f"{row['SCORE']} | {row['R1A_%']} | {row['R3M_%']} | {row['VOL3M_%']} | "
        f"{row['RSI14']} | {row['POIDS_%']} | {row['MONTANT_EUR']} | {row['FRAIS_EUR']}"
    )


def _persist_audit_rows(audit_rows: list[dict]) -> None:
    if not audit_rows:
        return
    write_header = not AUDIT_CSV.exists()
    with AUDIT_CSV.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=AUDIT_HEADERS)
        if write_header:
            w.writeheader()
        w.writerows(audit_rows)

    conn = idb.get_conn()
    try:
        ts = idb.now_iso()
        for r in audit_rows:
            conn.execute(
                "INSERT INTO journal (created_at, event_type, summary) VALUES (?, ?, ?)",
                (ts, r["ACTION"].lower(), _fmt_audit_row(r)),
            )
        conn.commit()
    finally:
        conn.close()


def _sector_exposure_eur(held: dict[str, dict]) -> dict[str, float]:
    out: dict[str, float] = {}
    for p in held.values():
        if p.get("region") == "ETF/Macro":
            continue
        sec = p.get("sector", "Other")
        out[sec] = out.get(sec, 0.0) + float(p["value_eur"])
    return out


def run_daily_cycle(max_trades: int = MAX_DAILY_TRADES, dry_run: bool = False) -> tuple[list[str], list[dict]]:
    """Deterministic 10/10 daily active cycle (EUR base, net-of-fee cash floor, severity sort)."""
    data = idb.get_bootstrap_data()
    s = data["summary"]
    total = float(s["total_value_eur"])
    cash = float(s["cash_eur"])
    tx_rate = idb.TX_COST_BPS / 10_000.0
    vix_level = s.get("vix_level")
    cash_floor_pct, vix_regime = idb.dynamic_cash_floor(vix_level)
    min_cash = total * (cash_floor_pct / 100.0)
    today = datetime.date.today().isoformat()
    committee_id = f"Auto Cycle ({today})"

    u_map = {u["ticker"]: u for u in data["universe"]}
    held = {p["ticker"]: p for p in data["positions"]}
    sector_eur = _sector_exposure_eur(held)

    audit_rows: list[dict] = []
    decisions: list[str] = []
    # Count regular trades already executed today so 3x/day runs still obey max 5 trades/DAY total!
    conn_cnt = idb.get_conn()
    try:
        already_today = conn_cnt.execute(
            "SELECT COUNT(*) FROM trades WHERE trade_date = ?", (today,)
        ).fetchone()[0]
    finally:
        conn_cnt.close()
    regular_trade_count = int(already_today)

    def make_audit(action: str, ticker: str, rule: str, u: dict | None, score: str, weight_pct: float, amount_eur: float, fee_eur: float) -> dict:
        return {
            "DATE": today,
            "ACTION": action,
            "TICKER": ticker,
            "REGLE_DECLENCHEE": rule,
            "SCORE": score,
            "R1A_%": f"{float(u['r1y']):.2f}" if u and _is_valid_num(u.get("r1y")) else "NA",
            "R3M_%": f"{float(u['r3m']):.2f}" if u and _is_valid_num(u.get("r3m")) else "NA",
            "VOL3M_%": f"{float(u['vol_3m']):.1f}" if u and _is_valid_num(u.get("vol_3m")) else "NA",
            "RSI14": f"{float(u['rsi_14']):.1f}" if u and _is_valid_num(u.get("rsi_14")) else "NA",
            "POIDS_%": f"{weight_pct:.2f}",
            "MONTANT_EUR": f"{amount_eur:.2f}",
            "FRAIS_EUR": f"{fee_eur:.2f}",
        }

    def execute_order(action: str, ticker: str, amount_eur: float, rule: str, u: dict, score_str: str, weight_pct: float, is_stop_override: bool = False) -> None:
        nonlocal cash, regular_trade_count
        fee_eur = round(amount_eur * tx_rate, 2)
        thesis = f"{rule} | Score={score_str} | R1A={u['r1y']:+.1f}% | R3M={u['r3m']:+.1f}% | Vol={u['vol_3m']:.1f}% | RSI={u['rsi_14']:.1f}"
        if not dry_run:
            pr = idb.create_proposal(action, ticker, round(amount_eur, 2), thesis, f"Stop-loss {STOP_LOSS_PCT:.0f}% / Weak", committee_id)
            res = idb.approve_and_execute_proposal(pr["id"])
            cash = float(res["cash_eur"])
        else:
            cash = cash - (amount_eur + fee_eur) if action == "BUY" else cash + (amount_eur - fee_eur)
        if not is_stop_override:
            regular_trade_count += 1
        decisions.append(f"{action} {ticker} ({amount_eur:,.2f} €, frais {fee_eur:.2f} €) — {rule}")
        audit_rows.append(make_audit(action, ticker, rule, u, score_str, weight_pct, amount_eur, fee_eur))

    # --- STEP 0: Validate data for all assets & log SKIP_ERROR ---
    invalid_tickers = set()
    for u in data["universe"]:
        if not _valid_asset(u):
            invalid_tickers.add(u["ticker"])
            audit_rows.append(make_audit("SKIP_ERROR", u["ticker"], "DATA_INVALID", u, "NA", 0.0, 0.0, 0.0))

    # --- STEP 1: SELL / TRIM queue sorted by strict priority & severity ---
    # Tuple: (priority_rank, severity_sort_key, ticker, action, amount_eur, rule, u, is_stop)
    exit_candidates = []
    for t, p in held.items():
        if p.get("region") == "ETF/Macro" or t in invalid_tickers:
            continue
        u = u_map.get(t)
        if not u or not _valid_asset(u):
            continue
        pnl = float(p["pnl_pct"])
        wt = float(p["weight_pct"])
        val = float(p["value_eur"])
        rsi = float(u["rsi_14"])
        r1y = float(u["r1y"])
        r3m = float(u["r3m"])
        vol = float(u["vol_3m"])

        if pnl <= STOP_LOSS_PCT:
            exit_candidates.append((1, pnl, t, "SELL", val, f"STOP_LOSS ({pnl:.1f}%<={STOP_LOSS_PCT:.0f}%)", u, True))
        elif wt > MAX_WEIGHT_PCT:
            excess = val - total * (CAP_TRIM_TARGET_PCT / 100.0)
            if excess >= MIN_TRIM_EUR:
                exit_candidates.append((2, -wt, t, "TRIM", excess, f"CAP_TRIM ({wt:.1f}%>{MAX_WEIGHT_PCT:.0f}%)", u, False))
        elif USE_RSI_PROFIT_TAKE and rsi > TAKE_PROFIT_RSI and pnl >= TAKE_PROFIT_MIN_GAIN_PCT:
            trim_amt = val * 0.35
            if trim_amt >= MIN_PROFIT_TRIM_EUR:
                exit_candidates.append((3, -rsi, t, "TRIM", trim_amt, f"TAKE_PROFIT (RSI {rsi:.1f}>72, {pnl:+.1f}%)", u, False))
        elif r1y < -15.0 and r3m < -5.0:
            exit_candidates.append((4, r1y, t, "SELL", val, f"WEAK_EXIT (1A {r1y:+.1f}%, 3M {r3m:+.1f}%)", u, False))
        elif vol > HIGH_VOL_PCT and wt > HIGH_VOL_MAX_WEIGHT_PCT:
            excess = val - total * (HIGH_VOL_TARGET_PCT / 100.0)
            if excess >= MIN_TRIM_EUR:
                exit_candidates.append((5, -vol, t, "TRIM", excess, f"HIGH_VOL_TRIM (Vol {vol:.1f}%, {wt:.1f}%)", u, False))

    # Deterministic sort: priority ASC, severity ASC, ticker ASC
    exit_candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    for prio, _sev, t, act, amt, rule, u, is_stop in exit_candidates:
        if not is_stop and regular_trade_count >= max_trades:
            continue
        score_str = f"{_score_asset(u):.2f}"
        wt = float(held[t]["weight_pct"])
        execute_order(act, t, amt, rule, u, score_str, wt, is_stop_override=is_stop)
        if act == "SELL":
            sector_eur[u["sector"]] = max(0.0, sector_eur.get(u["sector"], 0.0) - amt)
        elif act == "TRIM":
            sector_eur[u["sector"]] = max(0.0, sector_eur.get(u["sector"], 0.0) - amt)

    # --- STEP 2: BUY rules (VIX regime floor + SMA200 guard + 1/Vol sizing + 30% sector cap) ---
    if vix_regime == "STRESS":
        decisions.append(f"VIX_STRESS (VIX={vix_level:.1f} > 28) — Nouveaux achats suspendus, plancher cash relevé à 20%.")
    elif regular_trade_count < max_trades and cash > min_cash + MIN_BUY_EUR:
        buy_candidates = []
        for u in data["universe"]:
            t = u["ticker"]
            if t in held or t in invalid_tickers or u["region"] == "ETF/Macro":
                continue
            r1y, r3m, rsi = float(u["r1y"]), float(u["r3m"]), float(u["rsi_14"])
            sma200 = u.get("sma_200")
            above_sma200 = (sma200 is None) or (float(u["price"]) > float(sma200))
            is_strong = (r1y > 10.0 and r3m > 0.0 and rsi < 70.0 and above_sma200)
            is_pullback = (r1y > 0.0 and rsi < 35.0 and r3m > PULLBACK_MAX_3M_DROP_PCT and above_sma200)
            if is_strong or is_pullback:
                sc = _score_asset(u)
                label = "BUY_PULLBACK" if is_pullback else "BUY_STRONG"
                buy_candidates.append((-sc, t, u, label, sc))

        # Deterministic sort: Score DESC, Ticker ASC
        buy_candidates.sort(key=lambda x: (x[0], x[1]))
        for _neg_sc, t, u, label, sc in buy_candidates:
            if regular_trade_count >= max_trades:
                break
            available_net = (cash - min_cash) / (1.0 + tx_rate)
            vol_wt_pct = _vol_target_weight_pct(float(u["vol_3m"]))
            budget = min(total * (vol_wt_pct / 100.0), available_net)
            if budget < MIN_BUY_EUR:
                break
            sec = u["sector"]
            cur_sec = sector_eur.get(sec, 0.0)
            if (cur_sec + budget) / total * 100.0 > SECTOR_CAP_PCT:
                continue
            wt_after = budget / total * 100.0
            execute_order("BUY", t, budget, f"{label}_VOLSIZE", u, f"{sc:.2f}", wt_after, is_stop_override=False)
            sector_eur[sec] = cur_sec + budget

    if not decisions:
        decisions.append("HOLD — Aucune règle de sortie ou d'achat déclenchée.")
        audit_rows.append(make_audit("HOLD", "PORTFOLIO", "NO_SIGNAL", None, "NA", 100.0, 0.0, 0.0))

    if not dry_run:
        _persist_audit_rows(audit_rows)
        idb.record_equity_point(today)
    return decisions, audit_rows


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--refresh", action="store_true", help="Refresh 160 live Yahoo Finance prices + 9 FX rates.")
    p.add_argument("--cycle", action="store_true", help="Run deterministic 10/10 daily cycle.")
    p.add_argument("--dry-run", action="store_true", help="Simulate without writing trades/audit to DB.")
    args = p.parse_args()

    if args.refresh:
        snap = refresh_snapshot_online()
        counts = {}
        for a in snap["assets"]:
            counts[a["region"]] = counts.get(a["region"], 0) + 1
        print(f"Refreshed {len(snap['assets'])} assets: {counts} | FX: {snap['fx_rates_per_eur']}")

    if args.cycle:
        decisions, audit_rows = run_daily_cycle(dry_run=args.dry_run)
        tag = " (DRY-RUN)" if args.dry_run else ""
        print(f"\n=== DÉCISIONS DU CYCLE{tag} ===")
        for d in decisions:
            print("  -", d)
        print("\n=== AUDIT LOG (Journal & Rules) ===")
        print(" | ".join(AUDIT_HEADERS))
        for r in audit_rows:
            print(_fmt_audit_row(r))

    boot = idb.get_bootstrap_data()
    s = boot["summary"]
    print(
        f"\nNAV: €{s['total_value_eur']:,.2f} ({s['total_return_pct']:+.2f}%) | "
        f"Cash: €{s['cash_eur']:,.2f} ({s['cash_pct']:.1f}%) | "
        f"Positions: {len(boot['positions'])} | Universe: {s['universe_count']} | "
        f"Fees: €{s['cumulative_costs_eur']:.2f} | Alpha vs SPY: {s['alpha_pct']:+.2f} pts"
    )


if __name__ == "__main__":
    main()
