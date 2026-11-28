"""Genera los gráficos PNG de docs/STRATEGIES.md: un trade real (del backtest) por estrategia.

Cada gráfico marca la vela de la señal, la entrada, la salida, el stop loss, el take profit (si
existe y no es 0) y los niveles propios de la estrategia (umbral de gap, HOD, rango del ORB,
banda de ruido + VWAP, pivote HL/LH...). Lee los trades de results/ (no los genera) y las velas
de data/, así que necesita el dataset y el backtest en local.

Uso (desde la raíz del proyecto; matplotlib: pip install -r requirements-docs.txt):
    .venv/bin/python -m docs.make_strategy_charts            # todos
    .venv/bin/python -m docs.make_strategy_charts orb        # solo algunos (claves de EXAMPLES)
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import date as Date, datetime, time, timedelta
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import polars as pl  # noqa: E402

from strategies.small_caps.daily_stats import trading_calendar  # noqa: E402
from strategies.small_caps.engine import PROJECT_ROOT, RTH_END, RTH_START, load_tickers  # noqa: E402

OUT = PROJECT_ROOT / "docs" / "img"
SC = PROJECT_ROOT / "strategies" / "small_caps" / "results" / "backtest"
FU = PROJECT_ROOT / "strategies" / "futures" / "results" / "backtest"
BC = PROJECT_ROOT / "strategies" / "big_caps" / "results" / "backtest"

UP, DOWN = "#26a69a", "#ef5350"
C_ENTRY, C_STOP, C_TARGET, C_GAP, C_HOD, C_SIGNAL = "#1f77b4", "#d62728", "#2ca02c", "#7f7f7f", "#9467bd", "#ff9800"


@dataclass
class Example:
    title: str
    trades: Path
    ticker: str
    entry: datetime                 # hora de entrada del trade (NY)
    timeframe: str                  # velas del gráfico
    window: tuple[time, time] | None = None   # recorte del eje x (None = día completo 04:00-16:00)
    gap_pct: float | None = None    # umbral de gap sobre previous_day_close
    extras: list[str] = field(default_factory=list)   # hod | ibs | range | orb | band | pivot


EXAMPLES = {
    "gap_and_crap": Example(
        "gap_and_crap_py_broker · gap30_risk35_tpeod · 15min", SC / "gap_and_crap_py_broker/gap30_risk35_tpeod/15min/HOLDOUT_py_broker.parquet",
        "ASSX", datetime(2026, 11, 23, 9, 30), "15min", gap_pct=30),
    "vertical_spike": Example(
        "vertical_spike_py_broker · gap50_risk35_tp100 · 15min", SC / "vertical_spike_py_broker/gap50_risk35_tp100/15min/HOLDOUT_py_broker.parquet",
        "ALGS", datetime(2026, 11, 25, 10, 15), "15min", gap_pct=50),
    "vertical_spike_hod": Example(
        "vertical_spike_hod_py_broker · gap50_risk35_tp100 · 15min", SC / "vertical_spike_hod_py_broker/gap50_risk35_tp100/15min/HOLDOUT_hod_py_broker.parquet",
        "ALGS", datetime(2026, 11, 25, 10, 15), "15min", gap_pct=50, extras=["hod"]),
    "vertical_spike_hod_ibs": Example(
        "vertical_spike_hod_ibs_py_broker · gap40_risk35_tp100_ibs0.2 · 15min",
        SC / "vertical_spike_hod_ibs_py_broker/gap40_risk35_tp100_ibs0.2/15min/HOLDOUT_hod_ibs_py_broker.parquet",
        "ALGS", datetime(2026, 11, 25, 11, 0), "15min", gap_pct=40, extras=["hod", "ibs"]),
    "candle_spike": Example(
        "candle_spike_py_broker · gap500_risk35_tpeod · 15min", SC / "candle_spike_py_broker/gap500_risk35_tpeod/15min/HOLDOUT_py_broker.parquet",
        "TGL", datetime(2026, 10, 14, 4, 15), "15min", extras=["range"]),
    "orb": Example(
        "orb_py_broker · TQQQ_range15min · 1min", FU / "orb_py_broker/TQQQ_range15min/1min/HOLDOUT_py_broker.parquet",
        "TQQQ", datetime(2026, 9, 21, 9, 46), "1min", window=(time(9, 30), time(16, 0)), extras=["orb"]),
    "noise_band": Example(
        "noise_band_py_broker · TQQQ_lb14 · 1min", FU / "noise_band_py_broker/TQQQ_lb14/1min/HOLDOUT_py_broker.parquet",
        "TQQQ", datetime(2026, 11, 9, 10, 0), "1min", window=(time(9, 30), time(16, 0)), extras=["band"]),
    "mean_reversion": Example(
        "mean_reversion_py_broker · gap3.5_atr2 · 3min", BC / "mean_reversion_py_broker/gap3.5_atr2/3min/HOLDOUT_py_broker.parquet",
        "INTC", datetime(2026, 11, 24, 9, 51), "3min", window=(time(9, 30), time(16, 0)), extras=["pivot"]),
}


# --------------------------------------------------------------------------- datos

def naive(ts):
    return ts.replace(tzinfo=None) if ts is not None else None


def find_trade(ex: Example) -> dict:
    df = pl.read_parquet(ex.trades).filter(pl.col("ticker") == ex.ticker)
    df = df.filter(pl.col("entry_time").dt.replace_time_zone(None) == ex.entry)
    if df.is_empty():
        raise SystemExit(f"{ex.title}: no hay trade de {ex.ticker} a las {ex.entry}")
    return df.row(0, named=True)


def resample(one_min: pl.DataFrame, minutes: int) -> pl.DataFrame:
    return (one_min.group_by(pl.col("window_start").dt.truncate(f"{minutes}m"))
            .agg(pl.col("open").first(), pl.col("high").max(), pl.col("low").min(),
                 pl.col("close").last(), pl.col("volume").sum())
            .sort("window_start")
            .with_columns(window_end=pl.col("window_start") + pl.duration(minutes=minutes)))


def load_bars(ex: Example, day: Date) -> pl.DataFrame:
    if ex.timeframe == "3min":   # mean reversion: velas de 3 min desde 1 min, solo sesión regular
        b = load_tickers(day, [ex.ticker], "1min")[ex.ticker]
        t = pl.col("window_start").dt.time()
        b = resample(b.filter((t >= RTH_START) & (t < RTH_END)), 3)
    else:
        b = load_tickers(day, [ex.ticker], ex.timeframe)[ex.ticker]
    t = pl.col("window_start").dt.time()
    lo, hi = ex.window or (time(4, 0), RTH_END)
    return b.filter((t >= lo) & (t < hi)).sort("window_start")


# ------------------------------------------------------------------------- gráfico

def candles(ax, bars: pl.DataFrame, width: float):
    for r in bars.iter_rows(named=True):
        x = mdates.date2num(naive(r["window_start"]))
        color = UP if r["close"] >= r["open"] else DOWN
        ax.vlines(x, r["low"], r["high"], color=color, linewidth=0.8, zorder=2)
        body = abs(r["close"] - r["open"]) or (r["high"] - r["low"]) * 0.01 or 1e-6
        ax.add_patch(plt.Rectangle((x - width / 2, min(r["open"], r["close"])), width, body,
                                   facecolor=color, edgecolor=color, linewidth=0.5, zorder=3))


def hline(ax, y, x0, x1, color, label, style="--", lw=1.6):
    ax.plot([x0, x1], [y, y], linestyle=style, color=color, linewidth=lw, label=label, zorder=4)


def plot(key: str, ex: Example) -> dict:
    tr = find_trade(ex)
    day = tr["date"]
    bars = load_bars(ex, day)
    minutes = {"1min": 1, "3min": 3, "15min": 15}[ex.timeframe]
    width = minutes / (24 * 60) * 0.7
    entry_t, exit_t = naive(tr["entry_time"]), naive(tr["exit_time"])
    sig_t = naive(tr.get("signal_time")) or entry_t - timedelta(minutes=minutes)
    sig_bar = bars.filter(pl.col("window_start").dt.replace_time_zone(None) == sig_t)
    sig = sig_bar.row(0, named=True) if not sig_bar.is_empty() else None
    short = tr["side"] == "short"
    info = {"key": key, "ticker": tr["ticker"], "date": str(day), "side": tr["side"],
            "signal_time": f"{sig_t:%H:%M}", "entry_time": f"{entry_t:%H:%M}", "entry_price": tr["entry_price"],
            "stop_loss_price": tr["stop_loss_price"], "take_profit_price": tr["take_profit_price"],
            "exit_time": f"{exit_t:%H:%M}", "exit_price": tr["exit_price"], "exit_reason": tr["exit_reason"],
            "ret_prct": tr["ret_prct"], "MAE": tr["MAE"], "MFE": tr["MFE"],
            "previous_day_close": tr["previous_day_close"]}

    fig, (ax, axv) = plt.subplots(2, 1, figsize=(13, 7.2), sharex=True,
                                  gridspec_kw={"height_ratios": [4, 1], "hspace": 0.05})
    candles(ax, bars, width)
    xs = [mdates.date2num(naive(t)) for t in bars["window_start"]]
    axv.bar(xs, bars["volume"].to_list(), width=width, color="#9aa5b1")
    x0, x1 = xs[0], xs[-1] + width
    xe, xx = mdates.date2num(entry_t), mdates.date2num(exit_t)

    pre = bars.filter(pl.col("window_start").dt.time() < RTH_START)
    if not pre.is_empty():
        ax.axvspan(x0 - width, mdates.date2num(datetime.combine(day, RTH_START)) - width / 2,
                   color="#888", alpha=0.08, label="premarket")
    if sig is not None:
        xsig = mdates.date2num(sig_t)
        ax.axvspan(xsig - width * 0.75, xsig + width * 0.75, color=C_SIGNAL, alpha=0.25,
                   label=f"vela de la señal {sig_t:%H:%M}", zorder=1)
        info.update(signal_bar={k: sig[k] for k in ("open", "high", "low", "close")})
        rng = sig["high"] - sig["low"]
        if rng > 0:
            info["signal_ibs"] = (sig["close"] - sig["low"]) / rng
            info["signal_range_pct"] = (sig["high"] / sig["low"] - 1) * 100 if sig["low"] > 0 else None

    if ex.gap_pct is not None:
        gap = tr["previous_day_close"] * (1 + ex.gap_pct / 100)
        info["gap_level"] = gap
        hline(ax, gap, x0, x1, C_GAP, f"umbral gap +{ex.gap_pct:g}% = {gap:.4g}", ":", 1.4)
    if "hod" in ex.extras:
        hod = float(bars.filter(pl.col("window_start").dt.replace_time_zone(None) <= sig_t)["high"].max())
        hod = max(hod, tr["entry_price"])
        info.update(hod_at_signal=hod, stop_35=tr["entry_price"] * 1.35, stop_hod5=hod * 1.05)
        hline(ax, hod, x0, xe, C_HOD, f"HOD hasta la señal = {hod:.4g}", "-.", 1.2)
    if "orb" in ex.extras:
        rs, re = datetime.combine(day, time(9, 30)), datetime.combine(day, time(9, 30)) + timedelta(minutes=tr["range_minutes"])
        ax.add_patch(plt.Rectangle((mdates.date2num(rs), tr["range_low"]), mdates.date2num(re) - mdates.date2num(rs),
                                   tr["range_high"] - tr["range_low"], facecolor="#ffd54f", alpha=0.35,
                                   edgecolor="#f9a825", label=f"rango {tr['range_minutes']} min", zorder=1))
        hline(ax, tr["range_high"], mdates.date2num(rs), x1, "#f9a825", f"range high {tr['range_high']:.4g}", "-", 1)
        hline(ax, tr["range_low"], mdates.date2num(rs), x1, "#f9a825", f"range low {tr['range_low']:.4g}", "-", 1)
        info.update(range_high=tr["range_high"], range_low=tr["range_low"], range_minutes=tr["range_minutes"])
    if "band" in ex.extras:
        band = noise_band(ex.ticker, day, int(tr["lookback_days"]))
        bx = [mdates.date2num(naive(t)) for t in band["window_start"]]
        ax.plot(bx, band["upper"].to_list(), color="#8e24aa", linewidth=1.2, label="banda superior")
        ax.plot(bx, band["lower"].to_list(), color="#8e24aa", linewidth=1.2, label="banda inferior")
        ax.plot(bx, band["vwap"].to_list(), color="#ff7043", linewidth=1.1, label="VWAP")
        info.update(upper_band=tr["upper_band"], lower_band=tr["lower_band"], day_open=tr["day_open"],
                    sigma_pct=tr["sigma_pct"], vwap_at_entry=tr["vwap_at_entry"])
    if "pivot" in ex.extras:
        pv = naive(tr["pivot_time"])
        hline(ax, tr["pivot_level"], mdates.date2num(pv), xe, C_HOD,
              f"{'HL' if short else 'LH'} {pv:%H:%M} = {tr['pivot_level']:.4g}", "-.", 1.4)
        hline(ax, tr["open_bar_high" if short else "open_bar_low"], x0, x1, C_GAP,
              f"anulación: {'high' if short else 'low'} vela 09:30 = {tr['open_bar_high' if short else 'open_bar_low']:.4g}", ":", 1.2)
        info.update(pivot_level=tr["pivot_level"], pivot_time=f"{pv:%H:%M}", atr=tr["atr"],
                    atr_factor=tr["atr_factor"], prev_day_color=tr["prev_day_color"],
                    open_gap_pct=tr["open_gap_pct"], open_bar_high=tr["open_bar_high"], open_bar_low=tr["open_bar_low"])

    stop_label = "stop inicial (máx. banda sup. / VWAP)" if "band" in ex.extras else "stop loss"
    hline(ax, tr["stop_loss_price"], xe, xx, C_STOP, f"{stop_label} {tr['stop_loss_price']:.4g}")
    tp = tr["take_profit_price"]
    if tp is not None and tp > 0:
        hline(ax, tp, xe, xx, C_TARGET, f"take profit {tp:.4g}")
    ax.scatter([xe], [tr["entry_price"]], marker="v" if short else "^", s=170, color=C_ENTRY,
               edgecolor="black", zorder=6, label=f"entrada {tr['side']} {entry_t:%H:%M} @ {tr['entry_price']:.4g}")
    win = (tr["ret_prct"] or 0) > 0
    ax.scatter([xx], [tr["exit_price"]], marker="X", s=150, color=C_TARGET if win else C_STOP,
               edgecolor="black", zorder=6,
               label=f"salida {tr['exit_reason']} {exit_t:%H:%M} @ {tr['exit_price']:.4g} ({tr['ret_prct']:+.2f}%)")

    ax.set_title(f"{tr['ticker']} · {day} · {ex.title}", fontsize=12, loc="left")
    ax.set_ylabel("precio")
    axv.set_ylabel("volumen")
    ax.grid(alpha=0.25)
    axv.grid(alpha=0.25)
    ax.legend(loc="center left", bbox_to_anchor=(1.01, 0.5), fontsize=8.5, frameon=False)
    span_h = (x1 - x0) * 24
    axv.xaxis.set_major_locator(mdates.HourLocator(interval=2 if span_h > 8 else 1))
    axv.xaxis.set_minor_locator(mdates.MinuteLocator(byminute=[0, 30]))
    axv.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.set_xlim(x0 - width * 2, x1 + width)
    fig.autofmt_xdate(rotation=0, ha="center")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{key}.png"
    fig.savefig(path, dpi=110, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    info["image"] = str(path.relative_to(PROJECT_ROOT))
    return info


def noise_band(ticker: str, day: Date, lookback: int) -> pl.DataFrame:
    """Banda y VWAP del día (como noise_band_py_broker.prepare_day) para dibujarlos."""
    from strategies.futures.noise_band_py_broker import load_symbol, sigma_table
    cal = [d for d in trading_calendar() if d <= day]
    days = cal[-(lookback * 2 + 2):]
    b = load_symbol(ticker, days)
    t = pl.col("window_start").dt.time()
    rth = b.filter((t >= RTH_START) & (t < RTH_END))
    sig, opens, _ = sigma_table(rth, lookback)
    prev_close = rth.filter(pl.col("day") < day).sort("window_start")["close"][-1]
    o = opens[day]
    hi_ref, lo_ref = max(o, prev_close), min(o, prev_close)
    tp = (pl.col("high") + pl.col("low") + pl.col("close")) / 3
    return (rth.filter(pl.col("day") == day)
            .join(sig.filter(pl.col("day") == day).drop("day"), left_on=t, right_on="minute", how="left")
            .sort("window_start")
            .with_columns(upper=hi_ref * (1 + pl.col("sigma")), lower=lo_ref * (1 - pl.col("sigma")),
                          vwap=((tp * pl.col("volume")).cum_sum() / pl.col("volume").cum_sum()).shift(1).fill_null(o)))


if __name__ == "__main__":
    keys = sys.argv[1:] or list(EXAMPLES)
    infos = [plot(k, EXAMPLES[k]) for k in keys]
    print(json.dumps(infos, indent=1, default=str))
