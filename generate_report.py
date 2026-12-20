"""The Knight — Publication-Grade Visual & Markdown Portfolio Report Generator.

Generates:
  - outputs/knight_daily_report.png   (4-panel visual: Equity Curve, Regions, Position P&L, Weights vs 15% cap)
  - outputs/knight_report_latest.md   (full Markdown report: KPIs, trades, positions, Stock/FX attribution, audit log)
"""

from __future__ import annotations

import csv
import datetime
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import investpilot_db as idb

OUT_DIR = idb.BASE_DIR / "outputs"
DOCS_DIR = idb.BASE_DIR / "docs"
PNG_PATH = OUT_DIR / "knight_daily_report.png"
MD_PATH = OUT_DIR / "knight_report_latest.md"
DOCS_JSON = DOCS_DIR / "data.json"
AUDIT_CSV = idb.DATA_DIR / "audit_log.csv"


def setup_style() -> None:
    plt.rcParams.update({
        "figure.facecolor": "#0f172a",
        "axes.facecolor": "#1e293b",
        "axes.edgecolor": "#334155",
        "axes.labelcolor": "#cbd5e1",
        "text.color": "#f1f5f9",
        "xtick.color": "#94a3b8",
        "ytick.color": "#94a3b8",
        "axes.grid": True,
        "axes.axisbelow": True,
        "grid.color": "#253247",
        "grid.linewidth": 0.7,
        "font.family": "DejaVu Sans",
        "font.size": 9.5,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "legend.facecolor": "#0f172a",
        "legend.edgecolor": "#334155",
    })


def build_chart(data: dict) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    setup_style()
    s = data["summary"]
    positions = data["positions"]
    eq_pts = data["equity_history"]

    fig, axes = plt.subplots(2, 2, figsize=(13.5, 8.4), dpi=170)
    fig.suptitle(
        f"The Knight — Portfolio Report  |  NAV €{s['total_value_eur']:,.2f} ({s['total_return_pct']:+.2f}%)  "
        f"|  Alpha vs SPY: {s['alpha_pct']:+.2f} pts  |  VIX: {s.get('vix_level') or 'N/A'} ({s.get('vix_regime', '—')})",
        fontsize=13.2,
        fontweight="bold",
        color="#f8fafc",
        y=0.98,
    )

    # Panel 1: Equity Curve (The Knight vs SPY in EUR)
    ax1 = axes[0, 0]
    series = eq_pts if len(eq_pts) >= 2 else [
        {"date": "Init", "nav_eur": s["initial_capital_eur"], "bench_spy_eur": s["initial_capital_eur"]},
        eq_pts[0] if eq_pts else {"date": "Now", "nav_eur": s["total_value_eur"], "bench_spy_eur": s["initial_capital_eur"]},
    ]
    x = np.arange(len(series))
    navs = [p["nav_eur"] for p in series]
    spys = [p["bench_spy_eur"] for p in series]
    ax1.plot(x, navs, color="#38bdf8", lw=2.3, marker="o", ms=4, label="The Knight (€)")
    ax1.plot(x, spys, color="#fbbf24", lw=1.7, ls="--", label="SPY Benchmark (€)")
    lo, hi = min(min(navs), min(spys)), max(max(navs), max(spys))
    pad = max((hi - lo) * 0.28, 30)
    ax1.set_ylim(lo - pad, hi + pad)
    step = max(1, len(series) // 6)
    ticks = list(range(0, len(series), step))
    if (len(series) - 1) not in ticks:
        ticks.append(len(series) - 1)
    ax1.set_xticks(ticks)
    ax1.set_xticklabels([series[i]["date"] for i in ticks], fontsize=8.5)
    ax1.set_ylabel("Value (€)")
    ax1.set_title("Equity Curve — The Knight vs SPY (€)")
    ax1.legend(loc="upper left", fontsize=8.5)

    # Panel 2: Regional Exposure (€ & %)
    ax2 = axes[0, 1]
    reg_colors = {"FR/EU": "#10b981", "US": "#0ea5e9", "Asia": "#8b5cf6", "ETF/Macro": "#f59e0b", "Cash": "#64748b"}
    reg_items = list(s["region_totals_eur"].items())
    r_labels = [k for k, _ in reg_items]
    r_vals = [v for _, v in reg_items]
    r_pcts = [v / max(s["total_value_eur"], 1) * 100 for v in r_vals]
    bars = ax2.bar(r_labels, r_pcts, color=[reg_colors.get(k, "#0ea5e9") for k in r_labels], alpha=0.92, width=0.58)
    ax2.set_ylim(0, max(max(r_pcts, default=10) * 1.25, 40))
    ax2.set_ylabel("Share of Total NAV (%)")
    ax2.set_title("Regional Exposure (EUR Mark-to-Market)")
    ax2.grid(axis="x", visible=False)
    for b, pct, val in zip(bars, r_pcts, r_vals):
        ax2.text(b.get_x() + b.get_width() / 2, pct + 1.1, f"{pct:.1f}%\n(€{val:,.0f})", ha="center", va="bottom", fontsize=8.2, fontweight="bold")

    # Panel 3: Position Weights vs 15% Single-Stock Cap
    ax3 = axes[1, 0]
    if positions:
        pos_sorted = sorted(positions, key=lambda p: p["weight_pct"])
        pt = [p["ticker"] for p in pos_sorted]
        pw = [p["weight_pct"] for p in pos_sorted]
        pcol = ["#f59e0b" if p["region"] == "ETF/Macro" else ("#38bdf8" if p["weight_pct"] <= 15 else "#ef4444") for p in pos_sorted]
        ax3.barh(pt, pw, color=pcol, alpha=0.9, height=0.65)
        ax3.axvline(15.0, color="#ef4444", ls="--", lw=1.4, label="15% Single-Stock Cap")
        ax3.set_xlim(0, max(max(pw) * 1.18, 20))
        for i, wv in enumerate(pw):
            ax3.text(wv + 0.35, i, f"{wv:.1f}%", va="center", fontsize=8.0, fontweight="bold")
        ax3.legend(loc="lower right", fontsize=8.2)
    else:
        ax3.text(0.5, 0.5, "No active positions", ha="center", va="center", transform=ax3.transAxes)
    ax3.set_xlabel("Weight (% of NAV)")
    ax3.set_title("Position Weights vs. Risk Cap")
    ax3.grid(axis="y", visible=False)

    # Panel 4: Position P&L % (Stock Local vs FX Impact)
    ax4 = axes[1, 1]
    if positions:
        pos_pnl = sorted(positions, key=lambda p: p["pnl_pct"])
        pt = [p["ticker"] for p in pos_pnl]
        y = np.arange(len(pt))
        tot_p = [p["pnl_pct"] for p in pos_pnl]
        stk_p = [p["stock_pnl_pct"] for p in pos_pnl]
        fx_p = [p["fx_pnl_pct"] for p in pos_pnl]
        ax4.barh(y - 0.16, stk_p, height=0.32, color="#10b981", alpha=0.9, label="Stock (Local %)")
        ax4.barh(y + 0.16, fx_p, height=0.32, color="#a78bfa", alpha=0.9, label="FX Impact (%)")
        ax4.axvline(0, color="#94a3b8", lw=0.9)
        ax4.axvline(-10.0, color="#ef4444", ls=":", lw=1.3, label="Stop-Loss (-10%)")
        ax4.set_yticks(y)
        ax4.set_yticklabels(pt, fontsize=8.5)
        span_p = max(max(abs(v) for v in tot_p + stk_p + fx_p + [2.0]) * 1.35, 11.5)
        ax4.set_xlim(-max(11.5, span_p), span_p)
        if max(abs(v) for v in stk_p + fx_p) < 0.01:
            ax4.text(0.5, 0.5, "Day 0 — P&L activates after\nmarket open (Mon 21 Dec)", ha="center", va="center",
                     transform=ax4.transAxes, fontsize=9, color="#94a3b8",
                     bbox=dict(boxstyle="round,pad=0.45", facecolor="#0f172a", edgecolor="#334155"))
        ax4.legend(loc="lower right", fontsize=7.6)
    else:
        ax4.text(0.5, 0.5, "No active positions", ha="center", va="center", transform=ax4.transAxes)
    ax4.set_xlabel("Return Since Entry (%)")
    ax4.set_title("P&L Attribution: Stock vs. FX Impact")
    ax4.grid(axis="y", visible=False)

    fig.text(
        0.5, 0.012,
        f"100% Virtual Paper Trading (Zero Real Money)  •  160 Tracked Assets (50 FR/EU, 50 US, 50 Asia, 10 ETF/Macro)  •  Generated {datetime.date.today().isoformat()}",
        ha="center", fontsize=8.2, color="#64748b",
    )
    fig.tight_layout(rect=[0, 0.025, 1, 0.945])
    fig.savefig(PNG_PATH)
    plt.close(fig)
    return PNG_PATH


def build_markdown(data: dict) -> Path:
    s = data["summary"]
    positions = data["positions"]
    trades = data["trades"][:15]
    today = datetime.date.today().isoformat()

    lines = [
        f"# The Knight — Rapport Complet ({today})",
        "",
        "> **100 % Simulation Virtuelle** *(zéro argent réel, zéro ordre courtier)*",
        "",
        f"![The Knight Report Chart](knight_daily_report.png)",
        "",
        "## 1. Résumé Portefeuille (EUR)",
        "| Métrique | Valeur |",
        "|---|---:|",
        f"| **Valeur totale (NAV)** | **€{s['total_value_eur']:,.2f}** |",
        f"| **Performance cumulée** | **{s['total_return_pct']:+.2f}%** |",
        f"| **Benchmark SPY (€)** | {s['benchmark_return_pct']:+.2f}% |",
        f"| **Alpha vs SPY** | **{s['alpha_pct']:+.2f} pts** |",
        f"| **Cash disponible** | €{s['cash_eur']:,.2f} ({s['cash_pct']:.1f}% · plancher {s['dynamic_cash_floor_pct']:.0f}%) |",
        f"| **Régime `^VIX`** | `{s.get('vix_level')}` (**{s.get('vix_regime')}**) |",
        f"| **Frais simulés cumulés (`5 bps`)** | €{s['cumulative_costs_eur']:.2f} |",
        "",
        "## 2. Positions actuelles",
        "| Ticker | Région | Poids | Valeur (€) | P&L (€ / %) | Stock % | FX % | Alerte |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for p in positions:
        alert = "STOP" if p["stop_alert"] else ("CAP" if p["region"] != "ETF/Macro" and p["weight_pct"] > 15 else "OK")
        lines.append(
            f"| **{p['ticker']}** ({p['name']}) | {p['region']} | {p['weight_pct']:.1f}% | "
            f"€{p['value_eur']:,.2f} | €{p['pnl_eur']:+.2f} ({p['pnl_pct']:+.2f}%) | "
            f"{p['stock_pnl_pct']:+.2f}% | {p['fx_pnl_pct']:+.2f}% | {alert} |"
        )

    lines.extend([
        "",
        "## 3. Derniers achats / ventes (15 plus récents)",
        "| Date | Action | Ticker | Quantité | Montant (€) | Frais (€) | Thèse |",
        "|---|---|---|---:|---:|---:|---|",
    ])
    for t in trades:
        lines.append(
            f"| {t['trade_date']} | **{t['action']}** | {t['ticker']} | {t['shares']:.4f} | "
            f"€{t['amount_eur']:,.2f} | €{t['cost_eur']:.2f} | {(t['thesis'] or '')[:70]} |"
        )

    if AUDIT_CSV.exists():
        lines.extend(["", "## 4. Dernières lignes Audit Log (`audit_log.csv`)", "```text"])
        with AUDIT_CSV.open("r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        if rows:
            lines.append(" | ".join(rows[0]))
            for r in rows[-10:]:
                if r != rows[0]:
                    lines.append(" | ".join(r))
        lines.append("```")

    MD_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return MD_PATH


def build_docs_json(data: dict) -> Path:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    if PNG_PATH.exists():
        (DOCS_DIR / "knight_daily_report.png").write_bytes(PNG_PATH.read_bytes())
    payload = dict(data)
    payload["generated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    DOCS_JSON.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return DOCS_JSON


def main() -> None:
    data = idb.get_bootstrap_data()
    png = build_chart(data)
    md = build_markdown(data)
    dj = build_docs_json(data)
    print(f"REPORT GENERATED:\n  PNG : {png} ({png.stat().st_size:,} bytes)\n  MD  : {md} ({md.stat().st_size:,} bytes)\n  JSON: {dj} ({dj.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
