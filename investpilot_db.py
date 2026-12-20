"""SQLite database layer for The Knight (InvestPilot AI — 100% virtual paper-trading cockpit)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "investpilot.db"
SNAPSHOT_PATH = DATA_DIR / "universe_snapshot.json"

INITIAL_CAPITAL_EUR = 10_000.0
TX_COST_BPS = 5.0
MAX_SINGLE_STOCK_PCT = 15.0
MIN_CASH_PCT = 5.0
STOP_REVIEW_DD_PCT = -10.0


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, col_def: str) -> None:
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def init_db() -> None:
    conn = get_conn()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS fx_rates (
                currency TEXT PRIMARY KEY,
                per_eur REAL NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS universe (
                ticker TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                region TEXT NOT NULL,
                sector TEXT NOT NULL,
                currency TEXT NOT NULL,
                price REAL NOT NULL,
                price_date TEXT NOT NULL,
                r1w REAL,
                r1m REAL,
                r3m REAL,
                r1y REAL,
                vol_3m REAL,
                dd_1y REAL,
                rsi_14 REAL,
                sma_50 REAL,
                sma_200 REAL,
                signal TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS positions (
                ticker TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                region TEXT NOT NULL,
                sector TEXT NOT NULL,
                currency TEXT NOT NULL,
                shares REAL NOT NULL,
                avg_cost_eur REAL NOT NULL,
                avg_cost_local REAL DEFAULT 0,
                avg_fx_per_eur REAL DEFAULT 1,
                thesis TEXT DEFAULT '',
                invalidation TEXT DEFAULT '',
                opened_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS proposals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                committee_id TEXT NOT NULL,
                action TEXT NOT NULL,
                ticker TEXT NOT NULL,
                name TEXT NOT NULL,
                region TEXT NOT NULL,
                sector TEXT NOT NULL,
                amount_eur REAL NOT NULL,
                thesis TEXT NOT NULL,
                invalidation TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                decided_at TEXT
            );
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                proposal_id INTEGER,
                trade_date TEXT NOT NULL,
                action TEXT NOT NULL,
                ticker TEXT NOT NULL,
                shares REAL NOT NULL,
                price_local REAL NOT NULL,
                currency TEXT NOT NULL,
                price_eur REAL NOT NULL,
                amount_eur REAL NOT NULL,
                cost_eur REAL NOT NULL,
                thesis TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS journal (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS equity_history (
                date TEXT PRIMARY KEY,
                nav_eur REAL NOT NULL,
                cash_eur REAL NOT NULL,
                bench_spy_eur REAL NOT NULL,
                drawdown_pct REAL NOT NULL,
                vix REAL
            );
            """
        )
        # Safe migrations for pre-existing tables
        _ensure_column(conn, "universe", "sma_50", "REAL")
        _ensure_column(conn, "universe", "sma_200", "REAL")
        _ensure_column(conn, "positions", "avg_cost_local", "REAL DEFAULT 0")
        _ensure_column(conn, "positions", "avg_fx_per_eur", "REAL DEFAULT 1")

        defaults = {
            "initial_capital_eur": str(INITIAL_CAPITAL_EUR),
            "cash_eur": str(INITIAL_CAPITAL_EUR),
            "cumulative_costs_eur": "0.0",
            "benchmark_spy_shares": "",
            "last_committee_date": "2026-12-20",
            "vix_level": "",
            "vix_regime": "CALM",
            "dynamic_cash_floor_pct": str(MIN_CASH_PCT),
            "peak_nav_eur": str(INITIAL_CAPITAL_EUR),
            "macro_summary": json.dumps([
                "BCE (17 déc. 2026) : 3e hausse de taux (+25 bps, dépôt à 2,75 % dès le 23 déc.) face à une inflation énergétique persistante (~3,1 %).",
                "Fed : maintien higher-for-longer (4,00–4,25 %) et dollar fort (EUR/USD à 1,07, -9,1 % sur 1 an).",
                "Rotation sectorielle : leaders qualité US/FR (AI.PA, OR.PA, LLY, AMZN, V) résilients ; luxe FR en baisse (RMS -45 %, MC -40 %) ; Chine internet sous pression (0700.HK -43 %, 9988.HK -43 %)."
            ], ensure_ascii=False),
        }
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO state (key, value) VALUES (?, ?)", (k, v))

        # Backfill avg_cost_local / avg_fx_per_eur on legacy positions if 0
        fx_map = {r["currency"]: float(r["per_eur"]) for r in conn.execute("SELECT currency, per_eur FROM fx_rates").fetchall()}
        for p in conn.execute("SELECT ticker, currency, avg_cost_eur, avg_cost_local FROM positions").fetchall():
            if not p["avg_cost_local"] or float(p["avg_cost_local"]) == 0.0:
                fx = fx_map.get(p["currency"], 1.0)
                conn.execute(
                    "UPDATE positions SET avg_cost_local = ?, avg_fx_per_eur = ? WHERE ticker = ?",
                    (round(float(p["avg_cost_eur"]) * fx, 4), fx, p["ticker"]),
                )
        conn.commit()
    finally:
        conn.close()


def dynamic_cash_floor(vix: float | None) -> tuple[float, str]:
    if vix is None:
        return MIN_CASH_PCT, "UNKNOWN"
    if vix > 28.0:
        return 20.0, "STRESS"
    if vix >= 20.0:
        return 10.0, "ELEVATED"
    return MIN_CASH_PCT, "CALM"


def seed_from_snapshot(seed_proposals: bool = True) -> dict[str, Any]:
    init_db()
    if not SNAPSHOT_PATH.exists():
        raise FileNotFoundError(f"Missing snapshot: {SNAPSHOT_PATH}")
    snap = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    ts = now_iso()
    conn = get_conn()
    try:
        for ccy, rate in snap["fx_rates_per_eur"].items():
            conn.execute(
                "INSERT INTO fx_rates (currency, per_eur, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(currency) DO UPDATE SET per_eur=excluded.per_eur, updated_at=excluded.updated_at",
                (ccy, float(rate), ts),
            )
        if snap.get("vix") is not None:
            vix = float(snap["vix"])
            floor, regime = dynamic_cash_floor(vix)
            conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('vix_level', ?)", (f"{vix:.2f}",))
            conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('vix_regime', ?)", (regime,))
            conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('dynamic_cash_floor_pct', ?)", (f"{floor:.1f}",))

        for a in snap["assets"]:
            conn.execute(
                """
                INSERT INTO universe (
                    ticker, name, region, sector, currency, price, price_date,
                    r1w, r1m, r3m, r1y, vol_3m, dd_1y, rsi_14, sma_50, sma_200, signal
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    name=excluded.name, region=excluded.region, sector=excluded.sector,
                    currency=excluded.currency, price=excluded.price, price_date=excluded.price_date,
                    r1w=excluded.r1w, r1m=excluded.r1m, r3m=excluded.r3m, r1y=excluded.r1y,
                    vol_3m=excluded.vol_3m, dd_1y=excluded.dd_1y, rsi_14=excluded.rsi_14,
                    sma_50=excluded.sma_50, sma_200=excluded.sma_200, signal=excluded.signal
                """,
                (
                    a["ticker"], a["name"], a["region"], a["sector"], a["currency"],
                    a["price"], a["date"], a["r1w"], a["r1m"], a["r3m"], a["r1y"],
                    a["vol_3m"], a["dd_1y"], a["rsi_14"], a.get("sma_50"), a.get("sma_200"), a["signal"],
                ),
            )
        conn.commit()
    finally:
        conn.close()
    record_equity_point()
    return get_bootstrap_data()


def _to_eur(amount: float, currency: str, fx_map: dict[str, float]) -> float:
    rate = fx_map.get(currency, 1.0)
    return amount / rate if rate > 0 else amount


def record_equity_point(date_str: str | None = None) -> None:
    """Snapshot today's EUR NAV, cash, SPY benchmark, drawdown & VIX into equity_history."""
    init_db()
    boot = get_bootstrap_data()
    s = boot["summary"]
    dt = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    nav = float(s["total_value_eur"])
    cash = float(s["cash_eur"])
    init_cap = float(s["initial_capital_eur"])
    bench_eur = init_cap * (1.0 + float(s["benchmark_return_pct"]) / 100.0)
    vix_val = s.get("vix_level")

    conn = get_conn()
    try:
        prev_peak = float(conn.execute("SELECT value FROM state WHERE key='peak_nav_eur'").fetchone()[0])
        peak = max(prev_peak, nav)
        conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('peak_nav_eur', ?)", (str(round(peak, 2)),))
        dd_pct = (nav / peak - 1.0) * 100.0 if peak > 0 else 0.0
        conn.execute(
            """INSERT INTO equity_history (date, nav_eur, cash_eur, bench_spy_eur, drawdown_pct, vix)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(date) DO UPDATE SET
                   nav_eur=excluded.nav_eur, cash_eur=excluded.cash_eur,
                   bench_spy_eur=excluded.bench_spy_eur, drawdown_pct=excluded.drawdown_pct,
                   vix=excluded.vix""",
            (dt, round(nav, 2), round(cash, 2), round(bench_eur, 2), round(dd_pct, 3), vix_val),
        )
        conn.commit()
    finally:
        conn.close()


def get_bootstrap_data() -> dict[str, Any]:
    init_db()
    conn = get_conn()
    try:
        state_rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM state").fetchall()}
        fx_map = {r["currency"]: float(r["per_eur"]) for r in conn.execute("SELECT currency, per_eur FROM fx_rates").fetchall()}
        universe = [dict(r) for r in conn.execute("SELECT * FROM universe ORDER BY region, r1y DESC").fetchall()]
        u_map = {u["ticker"]: u for u in universe}

        for u in universe:
            u["price_eur"] = round(_to_eur(u["price"], u["currency"], fx_map), 2)
            sma200 = u.get("sma_200")
            u["above_sma200"] = bool(sma200 and float(u["price"]) > float(sma200))

        cash_eur = float(state_rows.get("cash_eur", INITIAL_CAPITAL_EUR))
        init_cap = float(state_rows.get("initial_capital_eur", INITIAL_CAPITAL_EUR))
        cum_costs = float(state_rows.get("cumulative_costs_eur", 0.0))

        positions = []
        invested_eur = 0.0
        region_totals: dict[str, float] = {"FR/EU": 0.0, "US": 0.0, "Asia": 0.0, "ETF/Macro": 0.0, "Cash": cash_eur}
        for r in conn.execute("SELECT * FROM positions ORDER BY ticker").fetchall():
            p = dict(r)
            u = u_map.get(p["ticker"])
            px_local = float(u["price"]) if u else 0.0
            cur_fx = fx_map.get(p["currency"], 1.0)
            px_eur = _to_eur(px_local, p["currency"], fx_map)
            val_eur = p["shares"] * px_eur
            cost_basis = p["shares"] * p["avg_cost_eur"]
            pnl_eur = val_eur - cost_basis
            pnl_pct = (pnl_eur / cost_basis * 100.0) if cost_basis > 0 else 0.0

            # Stock vs FX P&L attribution (in %)
            entry_local = float(p.get("avg_cost_local") or 0.0)
            entry_fx = float(p.get("avg_fx_per_eur") or cur_fx)
            stock_pnl_pct = ((px_local / entry_local - 1.0) * 100.0) if entry_local > 0 else 0.0
            fx_pnl_pct = ((entry_fx / cur_fx - 1.0) * 100.0) if (cur_fx > 0 and entry_fx > 0 and p["currency"] != "EUR") else 0.0

            invested_eur += val_eur
            region_totals[p["region"]] = region_totals.get(p["region"], 0.0) + val_eur
            p.update({
                "price_local": round(px_local, 2),
                "price_eur": round(px_eur, 2),
                "value_eur": round(val_eur, 2),
                "pnl_eur": round(pnl_eur, 2),
                "pnl_pct": round(pnl_pct, 2),
                "stock_pnl_pct": round(stock_pnl_pct, 2),
                "fx_pnl_pct": round(fx_pnl_pct, 2),
                "stop_alert": pnl_pct <= STOP_REVIEW_DD_PCT,
            })
            positions.append(p)

        total_value = cash_eur + invested_eur
        for p in positions:
            p["weight_pct"] = round(p["value_eur"] / total_value * 100.0, 2) if total_value > 0 else 0.0
        positions.sort(key=lambda x: -x["value_eur"])

        total_return_pct = (total_value / init_cap - 1.0) * 100.0 if init_cap > 0 else 0.0
        bench_shares_str = state_rows.get("benchmark_spy_shares", "")
        bench_ret_pct = 0.0
        if bench_shares_str and "SPY" in u_map:
            spy_eur = _to_eur(u_map["SPY"]["price"], u_map["SPY"]["currency"], fx_map)
            bench_val = float(bench_shares_str) * spy_eur
            bench_ret_pct = (bench_val / init_cap - 1.0) * 100.0

        proposals = [dict(r) for r in conn.execute("SELECT * FROM proposals ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, id DESC").fetchall()]
        for pr in proposals:
            u = u_map.get(pr["ticker"])
            if u:
                pr["price_local"] = u["price"]
                pr["currency"] = u["currency"]
                pr["r1m"] = u["r1m"]
                pr["r3m"] = u["r3m"]
                pr["r1y"] = u["r1y"]
                pr["vol_3m"] = u["vol_3m"]
                pr["rsi_14"] = u["rsi_14"]
                pr["signal"] = u["signal"]

        trades = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 100").fetchall()]
        journal = [dict(r) for r in conn.execute("SELECT * FROM journal ORDER BY id DESC LIMIT 60").fetchall()]
        equity_history = [dict(r) for r in conn.execute("SELECT * FROM equity_history ORDER BY date ASC").fetchall()]

        vix_raw = state_rows.get("vix_level", "")
        vix_level = float(vix_raw) if vix_raw else None
        floor_pct = float(state_rows.get("dynamic_cash_floor_pct", MIN_CASH_PCT))
        regime = state_rows.get("vix_regime", "UNKNOWN")

        return {
            "summary": {
                "initial_capital_eur": round(init_cap, 2),
                "total_value_eur": round(total_value, 2),
                "invested_eur": round(invested_eur, 2),
                "cash_eur": round(cash_eur, 2),
                "cash_pct": round(cash_eur / total_value * 100.0, 1) if total_value > 0 else 0.0,
                "total_return_pct": round(total_return_pct, 2),
                "benchmark_return_pct": round(bench_ret_pct, 2),
                "alpha_pct": round(total_return_pct - bench_ret_pct, 2),
                "cumulative_costs_eur": round(cum_costs, 2),
                "pending_count": sum(1 for pr in proposals if pr["status"] == "pending"),
                "universe_count": len(universe),
                "last_committee_date": state_rows.get("last_committee_date", ""),
                "vix_level": vix_level,
                "vix_regime": regime,
                "dynamic_cash_floor_pct": floor_pct,
                "region_totals_eur": {k: round(v, 2) for k, v in region_totals.items()},
                "macro_summary": json.loads(state_rows.get("macro_summary", "[]")),
            },
            "mandate": {
                "mode": "Autonomous Virtual / Zero Real Money (Mon–Fri 09:30 Paris)",
                "base_currency": "EUR",
                "risk_profile": "Dynamic + Volatility Sizing (1/Vol) + VIX Regime Floor",
                "max_single_stock_pct": MAX_SINGLE_STOCK_PCT,
                "min_cash_pct": floor_pct,
                "tx_cost_bps": TX_COST_BPS,
                "stop_review_dd_pct": STOP_REVIEW_DD_PCT,
                "sector_cap_pct": 30.0,
                "max_daily_trades": 5,
            },
            "fx_rates_per_eur": fx_map,
            "positions": positions,
            "proposals": proposals,
            "universe": universe,
            "trades": trades,
            "journal": journal,
            "equity_history": equity_history,
        }
    finally:
        conn.close()


def create_proposal(action: str, ticker: str, amount_eur: float, thesis: str, invalidation: str = "", committee_id: str = "Manual Proposal") -> dict[str, Any]:
    init_db()
    action = action.upper().strip()
    if action not in ("BUY", "ADD", "TRIM", "SELL"):
        raise ValueError(f"Unsupported action: {action}")
    if amount_eur <= 0:
        raise ValueError("Amount must be positive.")
    conn = get_conn()
    try:
        u = conn.execute("SELECT * FROM universe WHERE ticker = ?", (ticker,)).fetchone()
        if not u:
            raise ValueError(f"Unknown ticker: {ticker}")
        ts = now_iso()
        cur = conn.execute(
            """INSERT INTO proposals (committee_id, action, ticker, name, region, sector, amount_eur, thesis, invalidation, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (committee_id, action, ticker, u["name"], u["region"], u["sector"], float(amount_eur), thesis.strip(), invalidation.strip(), ts),
        )
        conn.execute(
            "INSERT INTO journal (created_at, event_type, summary) VALUES (?, ?, ?)",
            (ts, "proposal", f"Nouvelle proposition {action} {ticker} ({amount_eur:,.0f} €)."),
        )
        conn.commit()
        return {"id": cur.lastrowid, "ok": True}
    finally:
        conn.close()


def reject_proposal(proposal_id: int) -> dict[str, Any]:
    init_db()
    conn = get_conn()
    try:
        pr = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if not pr or pr["status"] != "pending":
            raise ValueError("Proposal not found or already decided.")
        ts = now_iso()
        conn.execute("UPDATE proposals SET status = 'rejected', decided_at = ? WHERE id = ?", (ts, proposal_id))
        conn.execute(
            "INSERT INTO journal (created_at, event_type, summary) VALUES (?, ?, ?)",
            (ts, "rejected", f"Proposition refusée : {pr['action']} {pr['ticker']} ({pr['amount_eur']:,.0f} €)."),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def approve_and_execute_proposal(proposal_id: int) -> dict[str, Any]:
    """Execute a virtual trade (5 bps cost, live EUR FX + entry FX attribution)."""
    init_db()
    conn = get_conn()
    try:
        pr = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if not pr or pr["status"] != "pending":
            raise ValueError("Proposal not found or already decided.")
        u = conn.execute("SELECT * FROM universe WHERE ticker = ?", (pr["ticker"],)).fetchone()
        if not u:
            raise ValueError(f"Asset {pr['ticker']} not in universe.")

        fx_map = {r["currency"]: float(r["per_eur"]) for r in conn.execute("SELECT currency, per_eur FROM fx_rates").fetchall()}
        state_rows = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM state").fetchall()}
        cash_eur = float(state_rows["cash_eur"])
        init_cap = float(state_rows["initial_capital_eur"])
        cum_costs = float(state_rows["cumulative_costs_eur"])
        bench_shares = state_rows.get("benchmark_spy_shares", "")

        px_local = float(u["price"])
        ccy = u["currency"]
        cur_fx = fx_map.get(ccy, 1.0)
        px_eur = _to_eur(px_local, ccy, fx_map)
        tx_rate = TX_COST_BPS / 10_000.0
        action = pr["action"].upper()
        amount_eur = float(pr["amount_eur"])
        ts = now_iso()

        if not bench_shares:
            spy = conn.execute("SELECT price, currency FROM universe WHERE ticker = 'SPY'").fetchone()
            if spy:
                spy_eur = _to_eur(float(spy["price"]), spy["currency"], fx_map)
                bench_shares = str(round(init_cap / spy_eur, 8))
                conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('benchmark_spy_shares', ?)", (bench_shares,))

        if action in ("BUY", "ADD"):
            cost_eur = amount_eur * tx_rate
            if cash_eur < amount_eur + cost_eur:
                raise ValueError(f"Cash insuffisant : besoin de {amount_eur + cost_eur:,.2f} €, disponible {cash_eur:,.2f} €.")
            shares_delta = amount_eur / px_eur
            pos = conn.execute("SELECT * FROM positions WHERE ticker = ?", (pr["ticker"],)).fetchone()
            if pos:
                old_shares = float(pos["shares"])
                old_cost_eur = old_shares * float(pos["avg_cost_eur"])
                old_cost_loc = old_shares * float(pos["avg_cost_local"] or (float(pos["avg_cost_eur"]) * cur_fx))
                new_shares = old_shares + shares_delta
                new_avg_eur = (old_cost_eur + amount_eur) / new_shares
                new_avg_loc = (old_cost_loc + shares_delta * px_local) / new_shares
                new_avg_fx = new_avg_loc / new_avg_eur if new_avg_eur > 0 else cur_fx
                conn.execute(
                    "UPDATE positions SET shares=?, avg_cost_eur=?, avg_cost_local=?, avg_fx_per_eur=?, thesis=?, invalidation=?, updated_at=? WHERE ticker=?",
                    (round(new_shares, 8), round(new_avg_eur, 4), round(new_avg_loc, 4), round(new_avg_fx, 6), pr["thesis"], pr["invalidation"], ts, pr["ticker"]),
                )
            else:
                conn.execute(
                    """INSERT INTO positions (ticker, name, region, sector, currency, shares, avg_cost_eur, avg_cost_local, avg_fx_per_eur, thesis, invalidation, opened_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (pr["ticker"], u["name"], u["region"], u["sector"], ccy, round(shares_delta, 8), round(px_eur, 4), round(px_local, 4), round(cur_fx, 6), pr["thesis"], pr["invalidation"], ts, ts),
                )
            cash_eur -= (amount_eur + cost_eur)
            cum_costs += cost_eur
            exec_amt = amount_eur
        elif action in ("TRIM", "SELL"):
            pos = conn.execute("SELECT * FROM positions WHERE ticker = ?", (pr["ticker"],)).fetchone()
            if not pos:
                raise ValueError(f"Position {pr['ticker']} absente du portefeuille.")
            shares_delta = float(pos["shares"]) if action == "SELL" else min(float(pos["shares"]), amount_eur / px_eur)
            exec_amt = shares_delta * px_eur
            cost_eur = exec_amt * tx_rate
            rem = float(pos["shares"]) - shares_delta
            if rem <= 1e-6:
                conn.execute("DELETE FROM positions WHERE ticker = ?", (pr["ticker"],))
            else:
                conn.execute("UPDATE positions SET shares=?, updated_at=? WHERE ticker=?", (round(rem, 8), ts, pr["ticker"]))
            cash_eur += (exec_amt - cost_eur)
            cum_costs += cost_eur
        else:
            raise ValueError(f"Unknown action: {action}")

        conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('cash_eur', ?)", (str(round(cash_eur, 2)),))
        conn.execute("INSERT OR REPLACE INTO state (key, value) VALUES ('cumulative_costs_eur', ?)", (str(round(cum_costs, 4)),))
        conn.execute("UPDATE proposals SET status = 'executed', decided_at = ? WHERE id = ?", (ts, proposal_id))
        conn.execute(
            """INSERT INTO trades (proposal_id, trade_date, action, ticker, shares, price_local, currency, price_eur, amount_eur, cost_eur, thesis)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (proposal_id, ts[:10], action, pr["ticker"], round(shares_delta, 6), px_local, ccy, round(px_eur, 2), round(exec_amt, 2), round(cost_eur, 4), pr["thesis"]),
        )
        conn.execute(
            "INSERT INTO journal (created_at, event_type, summary) VALUES (?, ?, ?)",
            (ts, "executed", f"EXÉCUTÉ (fictif) : {action} {pr['ticker']} — {exec_amt:,.0f} € @ {px_local:.2f} {ccy} (frais {cost_eur:.2f} €)."),
        )
        conn.commit()
        return {"ok": True, "ticker": pr["ticker"], "cash_eur": round(cash_eur, 2)}
    finally:
        conn.close()


if __name__ == "__main__":
    data = seed_from_snapshot()
    print(f"DB synced: {data['summary']['universe_count']} assets, VIX={data['summary']['vix_level']}, equity points={len(data['equity_history'])}")
