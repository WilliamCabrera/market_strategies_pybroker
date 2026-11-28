"""mean_reversion_py_broker: mean reversion intradía en big caps tras un gap (pybroker).

Universo (config/big_caps_strategies.toml [filters], medido con el día ANTERIOR):
  - cierre previo >= min_price. Volumen mínimo: solo si el config trae min_dollar_volume
    (volumen en $ de la sesión regular previa); de momento no se usa.
  - |gap| >= gap %, con gap = open de 09:30 / cierre previo (16:00) - 1 (arriba o abajo).
  - Dirección según el color del día anterior (sesión regular, close vs open):
        día anterior verde -> solo shorts      día anterior rojo -> solo longs
    (close == open: sin trade).

Velas: las del timeframe (3min por defecto) construidas desde 1 minuto, solo sesión regular,
desde 09:30 (nada de premarket). La primera vela (09:30) es la "vela de apertura".

Short (día anterior verde):
  - Higher low (HL): vela (desde la 2.ª, 09:33 con 3min) con low > low de la vela anterior.
    El HL activo es el último (cada HL nuevo sustituye al anterior); se conoce al cierre de su vela.
  - Señal (breakdown): el low de una vela posterior TOCA por debajo del low del HL activo
    (low < nivel; se consume). Ejemplo FIVN 2026-07-14 (3min): HL 09:33 low 24.74; la de 09:36
    hace low 24.65 -> señal (aunque cierre en 24.92) y entrada al open de 09:39.
  - Anulación: si alguna vela posterior a la de apertura (la de la señal incluida) hace un high
    > high de la vela de apertura, el setup short queda anulado el resto del día.
Long (día anterior rojo), espejo:
  - Lower high (LH): vela con high < high de la vela anterior. Ejemplo GDX 2026-07-14 (3min):
    highs 76.86 (09:30), 76.55, 76.5051 (09:36 = LH activo); la de 09:39 cierra en 76.525 >
    76.5051 (high 76.72) -> señal y entrada al open de 09:42.
  - Señal (breakout): el high de una vela supera el high del LH activo (high > nivel).
  - Anulación: low < low de la vela de apertura.

Ejecución (sin lookahead, 1 acción):
  - Entrada al OPEN de la vela siguiente a la de la señal (la ruptura se conoce al cierre de esa vela).
  - Stop loss: entrada -/+ atr_factor * ATR, con ATR = media del true range de las 5 últimas
    velas del timeframe hasta la de la señal (incluida), contando las del premarket si a esa
    hora aún no hay 5 desde las 09:30 (las señales siguen siendo solo desde las 09:30). Salta cuando el high/low de una vela lo TOCA (la de entrada incluida); salida al
    OPEN de la vela siguiente. Sin take profit.
  - Cierre justo antes de las 16:00: open de la última vela de la sesión (15:57 con 3min).
  - Un trade abierto a la vez por ticker; tras salir, otro HL/LH roto puede abrir otro trade.

Resultados (mismo formato que el resto, así los leen la API y el dashboard):
    strategies/big_caps/results/backtest/mean_reversion_py_broker/gap<G>_atr<K>/<tf>/<periodo>_py_broker.parquet
    strategies/big_caps/results/backtest/summary.parquet
    strategies/big_caps/results/day/mean_reversion_py_broker/gap<G>_atr<K>/<tf>/<fecha>_py_broker.parquet

Uso (desde la raíz del proyecto):
    python -m strategies.big_caps.mean_reversion_py_broker --date 2026-11-24        # un día
    python -m strategies.big_caps.mean_reversion_py_broker --date 2026-11-24 --ticker AAPL
    python -m strategies.big_caps.mean_reversion_py_broker --date 2026-11-24 --ticker AAPL --timeframe 3min --plot
    python -m strategies.big_caps.mean_reversion_py_broker                          # IS + OOS + holdout
    python -m strategies.big_caps.mean_reversion_py_broker --phase holdout --timeframe 3min 5min
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import sys
import time as _time
import tomllib
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date as Date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import polars as pl

from strategies.small_caps.engine import PROJECT_ROOT, RTH_END, RTH_START, TZ

STRATEGY = "mean_reversion_py_broker"
FAMILY = "big_caps"
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "big_caps_strategies.toml"
ATR_BARS = 5
TIMEFRAMES = {f"{m}min": m for m in (1, 2, 3, 5, 6, 10, 15, 30)}  # dividen 09:30 (570 min)
SIGNAL_COLUMNS = ["sig", "atr", "level", "last_hold"]
EXTRA_SCHEMA = {
    "prev_day_color": pl.Utf8,           # green | red
    "prev_day_open": pl.Float64,
    "open_gap_pct": pl.Float64,          # open 09:30 / cierre previo - 1, %
    "open_bar_high": pl.Float64,         # vela de apertura (09:30) del timeframe
    "open_bar_low": pl.Float64,
    "pivot_level": pl.Float64,           # low del HL (short) / high del LH (long) que se rompió
    "pivot_time": pl.Datetime("ns", TZ),
    "signal_time": pl.Datetime("ns", TZ),  # inicio de la vela que cerró rompiendo el pivot
    "atr": pl.Float64,                   # ATR(5) en la vela de la señal
    "atr_factor": pl.Float64,
}


@dataclass(frozen=True)
class Combo:
    gap: float
    atr_factor: float
    timeframe: str

    @property
    def tag(self) -> str:
        return f"gap{self.gap:g}_atr{self.atr_factor:g}"

    @property
    def label(self) -> str:
        return f"{STRATEGY} {self.tag} [{self.timeframe}]"

    def result_dir(self, mode: str) -> Path:
        from strategies.results import results_dir
        return results_dir(FAMILY) / mode / STRATEGY / self.tag / self.timeframe


def load_config(path: Path, timeframes: list[str] | None = None) -> tuple[dict, list[Combo]]:
    cfg = tomllib.loads(path.read_text())
    combos = []
    for r in cfg.get("run", []):
        if r.get("strategy") != "mean_reversion":
            continue
        for tf in timeframes or r.get("timeframes", ["3min"]):
            if tf not in TIMEFRAMES:
                sys.exit(f"timeframe '{tf}' no soportado. Disponibles: {', '.join(TIMEFRAMES)}")
            for p in r.get("params", []):
                if {"gap", "atr_factor"} - set(p):
                    sys.exit(f"{path}: {p}: faltan gap y/o atr_factor")
                combos.append(Combo(float(p["gap"]), float(p["atr_factor"]), tf))
    if not combos:
        sys.exit(f"{path}: no hay [[run]] de mean_reversion con params")
    return cfg, combos


# --------------------------------------------------------------------------- universo

def candidates(stats: pl.DataFrame, gap: float, min_price: float = 10.0,
               min_dollar_volume: float | None = None) -> pl.DataFrame:
    """ticker, date, side, previous_day_close, prev_day_open, prev_day_color, open_gap_pct."""
    return (
        stats.filter((pl.col("prev_close") > 0) & (pl.col("rth_open") > 0)
                     & (pl.col("prev_close") != pl.col("prev_open")))
        .with_columns(open_gap_pct=(pl.col("rth_open") / pl.col("prev_close") - 1) * 100,
                      prev_day_color=pl.when(pl.col("prev_close") > pl.col("prev_open"))
                      .then(pl.lit("green")).otherwise(pl.lit("red")))
        .filter((pl.col("open_gap_pct").abs() >= gap) & (pl.col("prev_close") >= min_price)
                & (pl.lit(True) if min_dollar_volume is None
                   else pl.col("prev_dollar_volume") >= min_dollar_volume))
        .select("ticker", "date",
                side=pl.when(pl.col("prev_day_color") == "green").then(pl.lit("short")).otherwise(pl.lit("long")),
                previous_day_close="prev_close", prev_day_open="prev_open", prev_day_color="prev_day_color",
                open_gap_pct="open_gap_pct")
        .sort("date", "ticker")
    )


# --------------------------------------------------------------------------- señales

def resample_rth(one_min: pl.DataFrame, minutes: int, premarket: bool = False) -> pl.DataFrame:
    """Velas del timeframe de la sesión regular (09:30-16:00) desde las de 1 minuto
    (premarket=True: también las de 04:00-09:30)."""
    t = pl.col("window_start").dt.time()
    b = one_min.filter((t >= (time(0, 0) if premarket else RTH_START)) & (t < RTH_END)).sort("window_start")
    if minutes > 1:
        b = (b.group_by(pl.col("window_start").dt.truncate(f"{minutes}m"))
             .agg(pl.col("open").first(), pl.col("high").max(), pl.col("low").min(),
                  pl.col("close").last(), pl.col("volume").sum())
             .sort("window_start"))
    return b.select("window_start", "open", "high", "low", "close", "volume").with_columns(
        window_end=pl.col("window_start") + pl.duration(minutes=minutes))


def atr_series(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = ATR_BARS) -> np.ndarray:
    prev_c = np.concatenate([[np.nan], c[:-1]])
    tr = np.where(np.isnan(prev_c), h - l, np.maximum(h, prev_c) - np.minimum(l, prev_c))
    out = np.full(len(tr), np.nan)
    for k in range(n - 1, len(tr)):
        out[k] = tr[k - n + 1: k + 1].mean()
    return out


def compute_signals(h: np.ndarray, l: np.ndarray, c: np.ndarray, side: str,
                    entry_ok: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """sig (0/1), nivel roto y vela del HL/LH por vela. Se decide con datos hasta el cierre de
    cada vela j."""
    n = len(h)
    sig = np.zeros(n, dtype=np.int8)
    level = np.full(n, np.nan)
    pivot = np.full(n, -1, dtype=np.int64)
    short = side == "short"
    # el long es el espejo del short: se trabaja con -precio y se cambia high por low
    x_lo, x_hi = (l, h) if short else (-h, -l)
    open_hi = x_hi[0]
    active, active_i = None, -1
    for j in range(1, n):
        if x_hi[j] > open_hi:
            break                                 # setup anulado el resto del día
        if active is not None and x_lo[j] < active:   # ruptura por toque (low < HL / high > LH)
            if entry_ok[j]:
                sig[j], level[j], pivot[j] = 1, active if short else -active, active_i
            active, active_i = None, -1           # el HL/LH roto se consume
        if x_lo[j] > x_lo[j - 1]:                 # HL (short) / LH (long): conocido al cierre de j
            active, active_i = x_lo[j], j
    return sig, level, pivot


def prepare_day(one_min: pl.DataFrame, minutes: int, side: str) -> pl.DataFrame | None:
    """Velas del timeframe de un ticker-día + columnas de señal. La última vela es la de cierre
    (empieza a 16:00 - timeframe); su open es la salida eod. None si no hay vela de 09:30."""
    b = resample_rth(one_min, minutes)
    if b.height < 3 or b["window_start"][0].time() != RTH_START:
        return None
    # se mantiene la posición en las velas que terminan a más tardar en la última (16:00 - tf)
    close_time = (datetime.combine(Date.today(), RTH_END) - timedelta(minutes=minutes)).time()
    held = np.array([e <= close_time for e in b["window_end"].dt.time().to_list()])
    n = b.height
    last_hold = np.zeros(n, dtype=np.int8)
    idx = np.flatnonzero(held)
    if len(idx) == 0:
        return None
    last_hold[idx[-1]] = 1
    # entrada al open de la vela siguiente, que tiene que ser una vela mantenida
    entry_ok = np.zeros(n, dtype=bool)
    entry_ok[:-1] = held[1:]
    h, l, c = (b[k].to_numpy() for k in ("high", "low", "close"))
    # ATR con las velas del premarket delante, así ya hay ATR(5) en las primeras velas de 09:30
    full = resample_rth(one_min, minutes, premarket=True)
    full = full.with_columns(atr=pl.Series(atr_series(*(full[k].to_numpy() for k in ("high", "low", "close")))))
    atr = b.select("window_start").join(full.select("window_start", "atr"), on="window_start",
                                        how="left")["atr"].fill_null(np.nan).to_numpy()
    entry_ok &= ~np.isnan(atr)
    sig, level, pivot = compute_signals(h, l, c, side, entry_ok)
    return b.with_columns(sig=pl.Series(sig), atr=pl.Series(atr), level=pl.Series(level),
                          pivot_i=pl.Series(pivot), last_hold=pl.Series(last_hold))


# --------------------------------------------------------------------------- pybroker

def make_exec_fn(atr_factor: float, journal: dict):
    from pybroker import ExecContext, PriceType

    def exec_fn(ctx: ExecContext) -> None:
        s = ctx.session
        pos = ctx.long_pos() or ctx.short_pos()
        if pos is not None:
            t = s.get("open")
            if t is None:  # primera vela con la posición: la entrada se llenó en este open
                p = s["pending"]
                entry = float(pos.entries[0].price)
                stop = entry + atr_factor * p["atr"] if p["side"] == "short" else entry - atr_factor * p["atr"]
                t = {**p, "entry_price": entry, "stop": stop, "exit_reason": None, "exit_signal_time": None}
                s["open"] = t
                journal[(ctx.symbol, pd.Timestamp(ctx.dt))] = t
            if t["exit_reason"] is not None:
                return
            short = t["side"] == "short"
            hit_stop = float(ctx.high[-1]) >= t["stop"] if short else float(ctx.low[-1]) <= t["stop"]
            if hit_stop or ctx.last_hold[-1] == 1:
                t["exit_reason"] = "stop_loss" if hit_stop else "eod"
                t["exit_signal_time"] = pd.Timestamp(ctx.dt)
                if short:
                    ctx.cover_all_shares()
                    ctx.cover_fill_price = PriceType.OPEN
                else:
                    ctx.sell_all_shares()
                    ctx.sell_fill_price = PriceType.OPEN
            return

        s["open"] = None
        if ctx.sig[-1] != 1:
            return
        side = s["side"]
        s["pending"] = {"side": side, "atr": float(ctx.atr[-1]), "level": float(ctx.level[-1]),
                        "signal_time": pd.Timestamp(ctx.dt)}
        if side == "short":
            ctx.sell_shares = 1
            ctx.sell_fill_price = PriceType.OPEN
        else:
            ctx.buy_shares = 1
            ctx.buy_fill_price = PriceType.OPEN

    exec_fn.__name__ = STRATEGY
    return exec_fn


def run_combo_day(day: Date, combo: Combo, jobs: list[dict], one_min: dict[str, pl.DataFrame]
                  ) -> tuple[pl.DataFrame, list[str]]:
    """Corre una combinación sobre los candidatos de un día (un backtest de pybroker)."""
    import pybroker
    from pybroker import PriceType, Strategy, StrategyConfig
    from pybroker.scope import StaticScope

    from strategies.small_caps.engine import day_context
    from strategies.small_caps.py_broker.engine_py_broker import OUTPUT_SCHEMA, check_columns

    schema = {**OUTPUT_SCHEMA, **EXTRA_SCHEMA}
    minutes = TIMEFRAMES[combo.timeframe]
    errors: list[str] = []
    prepared: dict[str, pl.DataFrame] = {}
    info = {j["ticker"]: j for j in jobs}
    for j in jobs:
        df = one_min.get(j["ticker"])
        p = prepare_day(df, minutes, j["side"]) if df is not None and not df.is_empty() else None
        if p is None:
            errors.append(f"{j['ticker']} {day}: sin vela de 09:30 o sin velas suficientes")
            continue
        if p["sig"].sum() > 0:
            prepared[j["ticker"]] = p
    if not prepared:
        return pl.DataFrame(schema=schema), errors

    pybroker.disable_progress_bar()
    pybroker.disable_logging()
    pybroker.unregister_columns(sorted(StaticScope.instance().custom_data_cols))
    pybroker.register_columns(SIGNAL_COLUMNS)
    frame = (pl.concat([p.with_columns(symbol=pl.lit(t)) for t, p in prepared.items()])
             .select(date=pl.col("window_start").dt.replace_time_zone(None), symbol="symbol",
                     open="open", high="high", low="low", close="close", volume="volume",
                     sig="sig", atr=pl.col("atr").fill_nan(0.0), level=pl.col("level").fill_nan(0.0),
                     last_hold="last_hold")
             .sort("symbol", "date").to_pandas())
    config = StrategyConfig(initial_cash=10_000_000, round_fill_price=False, round_test_result=False,
                            exit_on_last_bar=True, exit_cover_fill_price=PriceType.CLOSE,
                            exit_sell_fill_price=PriceType.CLOSE)
    journal: dict = {}
    strategy = Strategy(frame, start_date=datetime.combine(day, time.min),
                        end_date=datetime.combine(day, time.max), config=config)
    sides = {t: info[t]["side"] for t in prepared}
    exec_fn = make_exec_fn(combo.atr_factor, journal)

    def with_side(ctx):
        ctx.session.setdefault("side", sides[ctx.symbol])
        exec_fn(ctx)
    with_side.__name__ = STRATEGY
    strategy.add_execution(with_side, sorted(prepared))
    result = strategy.backtest()
    if result is None or result.trades.empty:
        return pl.DataFrame(schema=schema), errors

    rows = []
    for tr in result.trades.reset_index().itertuples(index=False):
        entry_ts = pd.Timestamp(tr.entry_date)
        t = journal.get((tr.symbol, entry_ts), {})
        rows.append(_trade_row(tr, t, prepared[tr.symbol], one_min[tr.symbol], info[tr.symbol],
                               combo, day_context(one_min[tr.symbol])))
    return check_columns(pl.DataFrame(rows, schema=schema).sort("ticker", "entry_time")), errors


def _trade_row(tr, t: dict, bars: pl.DataFrame, full_day: pl.DataFrame, job: dict, combo: Combo,
               context: dict) -> dict:
    from strategies.small_caps.engine import make_trade

    naive = bars.with_columns(naive=pl.col("window_start").dt.replace_time_zone(None))
    entry_ts, exit_ts = pd.Timestamp(tr.entry_date), pd.Timestamp(tr.exit_date)
    entry_time = naive.filter(pl.col("naive") == entry_ts.to_pydatetime())["window_start"][0]
    exit_bar = naive.filter(pl.col("naive") == exit_ts.to_pydatetime())
    exit_time = (exit_bar["window_end"][0] if t.get("exit_signal_time") == exit_ts
                 else exit_bar["window_start"][0])
    entry_price, exit_price = float(tr.entry), float(tr.exit)
    side = t.get("side") or tr.type
    short = side == "short"
    stop = t.get("stop")
    held = bars.filter((pl.col("window_start") >= entry_time) & (pl.col("window_start") < exit_time))
    highs = [entry_price, exit_price, *held["high"].to_list()]
    lows = [entry_price, exit_price, *held["low"].to_list()]
    worst, best = (max(highs), min(lows)) if short else (min(lows), max(highs))
    ret = entry_price - exit_price if short else exit_price - entry_price
    pdc = job["previous_day_close"]

    sig_ts = t.get("signal_time")
    sig_bar = naive.filter(pl.col("naive") == sig_ts.to_pydatetime()) if sig_ts is not None else None
    signal_time = sig_bar["window_start"][0] if sig_bar is not None and sig_bar.height else None
    pivot_i = int(sig_bar["pivot_i"][0]) if sig_bar is not None and sig_bar.height else -1
    pivot_time = bars["window_start"][pivot_i] if pivot_i >= 0 else None

    row = make_trade(
        strategy=STRATEGY, ticker=tr.symbol, date=entry_time.date(), side=side,
        previous_day_close=pdc, gap_percentage=combo.gap,
        gap_from_prev_day=(entry_price / pdc - 1) * 100,
        entry_time=entry_time, entry_price=entry_price, stop_loss_price=stop, take_profit_price=None,
        exit_time=exit_time, exit_price=exit_price, exit_reason=t.get("exit_reason") or "eod",
        volume=float(full_day.filter(pl.col("window_start") < entry_time)["volume"].sum()),
        MAE=abs(worst - entry_price) / entry_price * 100,
        MFE=abs(best - entry_price) / entry_price * 100,
        risk_prct=abs(stop - entry_price) / entry_price * 100 if stop is not None else None,
        target_prct=None, **context,
    )
    row["return"] = float(ret)
    row["ret_prct"] = float(ret / entry_price * 100)
    row.update(
        stop_mode="touch", pb_trade_id=int(tr.id), pb_type=tr.type, pb_shares=float(tr.shares),
        pb_entry=entry_price, pb_exit=exit_price, pb_pnl=float(tr.pnl), pb_return_pct=float(tr.return_pct),
        pb_agg_pnl=float(tr.agg_pnl), pb_bars=int(tr.bars), pb_pnl_per_bar=float(tr.pnl_per_bar),
        pb_stop=None, pb_mae=float(tr.mae), pb_mfe=float(tr.mfe),
        prev_day_color=job["prev_day_color"], prev_day_open=job["prev_day_open"],
        open_gap_pct=job["open_gap_pct"], open_bar_high=float(bars["high"][0]),
        open_bar_low=float(bars["low"][0]), pivot_level=t.get("level"), pivot_time=pivot_time,
        signal_time=signal_time, atr=t.get("atr"), atr_factor=combo.atr_factor,
    )
    return row


def _run_one_day(day: Date, combos: list[Combo], jobs: dict[int, list[dict]]):
    """Worker: todas las combinaciones de un día. Devuelve ({combo: trades}, errores)."""
    from strategies.small_caps.engine import load_tickers
    tickers = sorted({j["ticker"] for js in jobs.values() for j in js})
    one_min = load_tickers(day, tickers, "1min")
    out, errors = {}, []
    for i, js in jobs.items():
        try:
            trades, errs = run_combo_day(day, combos[i], js, one_min)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{combos[i].label} {day}: {type(e).__name__}: {e}")
            continue
        errors += errs
        if not trades.is_empty():
            out[i] = trades
    return out, errors


# --------------------------------------------------------------------------- gráfico

ENTRY_COLOR, STOP_COLOR, PIVOT_COLOR, WIN, LOSS = "#42a5f5", "#ef5350", "#ffb74d", "#66bb6a", "#ef5350"


def _naive(ts):
    return ts.replace(tzinfo=None) if ts is not None else None


def plot_day(ticker: str, day: Date, timeframe: str, trades: dict[str, pl.DataFrame], note: str,
             open_browser: bool = True) -> Path:
    """Velas del día (+ el anterior) con los trades de cada combinación: entrada, salida, stop,
    nivel del HL/LH roto y high/low de la vela de apertura. Se abre en una pestaña nueva."""
    import plotly.graph_objects as go

    from strategies.chart import OUT_DIR, make_figure, save_figure

    fig, day, shown, _ = make_figure(ticker, day, timeframe, prev=1)
    first = next((t for t in trades.values() if not t.is_empty()), None)
    if first is not None:
        x0, x1 = datetime.combine(day, RTH_START), datetime.combine(day, RTH_END)
        for col, name in (("open_bar_high", "high vela 09:30"), ("open_bar_low", "low vela 09:30")):
            y = float(first[col][0])
            fig.add_trace(go.Scatter(x=[x0, x1], y=[y, y], mode="lines", name=f"{name} {y:.4g}",
                                     line=dict(color="#9e9e9e", width=1, dash="dash")), row=1, col=1)
    n = 0
    for tag, df in trades.items():
        for t in df.sort("entry_time").iter_rows(named=True):
            n += 1
            g = f"{tag}#{n}"
            short = t["side"] == "short"
            ein, eout = _naive(t["entry_time"]), _naive(t["exit_time"])
            win = t["ret_prct"] > 0
            label = f"#{n} {tag} {t['side']} {t['ret_prct']:+.2f}% ({t['exit_reason']})"
            if t["pivot_time"] is not None and t["signal_time"] is not None:
                fig.add_trace(go.Scatter(
                    x=[_naive(t["pivot_time"]), _naive(t["signal_time"])], y=[t["pivot_level"]] * 2,
                    mode="lines", legendgroup=g, showlegend=False, hoverinfo="skip",
                    line=dict(color=PIVOT_COLOR, width=1.5, dash="dot")), row=1, col=1)
            fig.add_trace(go.Scatter(
                x=[ein, eout], y=[t["stop_loss_price"]] * 2, mode="lines", legendgroup=g, showlegend=False,
                name=f"stop {t['stop_loss_price']:.4g}", line=dict(color=STOP_COLOR, width=2, dash="dash")),
                row=1, col=1)
            fig.add_trace(go.Scatter(
                x=[ein, eout], y=[t["entry_price"], t["exit_price"]], mode="lines", legendgroup=g,
                showlegend=False, hoverinfo="skip", line=dict(color="#e0e0e0", width=1, dash="dot")), row=1, col=1)
            fig.add_trace(go.Scatter(
                x=[ein], y=[t["entry_price"]], mode="markers", legendgroup=g, name=label,
                marker=dict(symbol="triangle-down" if short else "triangle-up", size=14, color=ENTRY_COLOR,
                            line=dict(color="white", width=1)),
                hovertemplate=(f"entrada {t['side']} %{{y:.4g}}<br>stop {t['stop_loss_price']:.4g} "
                               f"(ATR {t['atr']:.4g} × {t['atr_factor']:g})<br>"
                               f"{'HL' if short else 'LH'} {t['pivot_level']:.4g}<extra>#{n}</extra>")),
                row=1, col=1)
            fig.add_trace(go.Scatter(
                x=[eout], y=[t["exit_price"]], mode="markers", legendgroup=g, showlegend=False,
                marker=dict(symbol="x", size=12, color=WIN if win else LOSS, line=dict(color="white", width=1)),
                hovertemplate=f"salida {t['exit_reason']} %{{y:.4g}}<br>{t['ret_prct']:+.2f}%<extra>#{n}</extra>"),
                row=1, col=1)
    title = fig.layout.title.text.replace("<br><sup>", f" · mean reversion<br><sup>{note} · ", 1)
    fig.update_layout(title=title)
    path = save_figure(fig, OUT_DIR / f"mean_reversion_{ticker}_{day}_{timeframe}.html", open_browser)
    print(f"\nGráfico ({n} trades) → {path}")
    return path


def candidate_note(stats: pl.DataFrame, ticker: str, day: Date, gap: float, filters: dict) -> str:
    """Por qué el ticker es (o no) candidato ese día."""
    r = stats.filter((pl.col("ticker") == ticker) & (pl.col("date") == day))
    if r.is_empty() or r["prev_close"][0] is None:
        return "sin datos del día anterior: no es candidato"
    r = r.row(0, named=True)
    g = (r["rth_open"] / r["prev_close"] - 1) * 100
    color = "verde" if r["prev_close"] > r["prev_open"] else "rojo" if r["prev_close"] < r["prev_open"] else "plano"
    parts = [f"gap {g:+.2f}%", f"día anterior {color}", f"vol$ previo {r['prev_dollar_volume'] / 1e6:,.0f} M"]
    why = []
    if abs(g) < gap:
        why.append(f"|gap| < {gap:g}%")
    if color == "plano":
        why.append("día anterior plano")
    if r["prev_close"] < filters.get("min_price", 10.0):
        why.append("precio < mínimo")
    if filters.get("min_dollar_volume") is not None and r["prev_dollar_volume"] < filters["min_dollar_volume"]:
        why.append("vol$ < mínimo")
    parts.append(f"NO candidato ({', '.join(why)})" if why else ("busca shorts" if color == "verde" else "busca longs"))
    return " · ".join(parts)


# --------------------------------------------------------------------------- CLI

def main():
    from strategies.big_caps.daily_stats import load_stats
    from strategies.results import results_dir
    from strategies.small_caps.pipeline import print_table, summarize, tradable_days, write
    from strategies.small_caps.progress import Progress
    from strategies.small_caps.pipeline import upsert_summary
    from strategies.small_caps.walk_forward import DEFAULT_PLAN, PHASES, load_plan, periods

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--date", type=Date.fromisoformat, help="modo día: solo esta fecha")
    ap.add_argument("--ticker", nargs="+", help="modo día: solo estos tickers (si son candidatos)")
    ap.add_argument("--phase", choices=PHASES, default="all")
    ap.add_argument("--windows", nargs="+", metavar="ID")
    ap.add_argument("--timeframe", nargs="+", help="sustituye a los timeframes del config (3min 5min ...)")
    ap.add_argument("--workers", type=int, help="por defecto, [execution].workers del config")
    ap.add_argument("--atr-factor", type=float, nargs="+", help="solo estas combinaciones del config (atr_factor)")
    ap.add_argument("--plot", action="store_true",
                    help="modo día con UN ticker: gráfico con entrada, salida y stop en una pestaña del navegador")
    args = ap.parse_args()

    cfg, combos = load_config(args.config, args.timeframe)
    if args.atr_factor:
        combos = [c for c in combos if c.atr_factor in args.atr_factor]
        if not combos:
            sys.exit(f"ninguna combinación del config tiene atr_factor {args.atr_factor}")
    if args.plot:
        if not args.date or not args.ticker or len(args.ticker) != 1:
            ap.error("--plot necesita --date y un solo --ticker")
        if len({c.timeframe for c in combos}) != 1:
            ap.error("--plot necesita un solo timeframe (--timeframe 3min)")
    filters = cfg.get("filters", {})
    workers = args.workers or int(cfg.get("execution", {}).get("workers", 6))
    tradable = tradable_days()
    if args.date:
        if args.date not in tradable:
            sys.exit(f"{args.date}: no hay datos de ese día (o de su día previo)")
        pers, days_of, all_days = [], {}, [args.date]
    else:
        if args.ticker:
            ap.error("--ticker solo vale con --date")
        pers = periods(load_plan(args.plan), args.phase, tradable[-1], args.windows)
        days_of = {p: [d for d in tradable if p.start <= d <= p.end] for p in pers}
        all_days = sorted({d for ds in days_of.values() for d in ds})
        if not all_days:
            sys.exit("Los periodos elegidos no tienen días descargados")
    mode = f"día {args.date}" if args.date else f"fase {args.phase.upper()} · {len(pers)} periodos"
    print(f"Mean reversion big caps py_broker · {mode} · {len(all_days)} días · {len(combos)} combinaciones · "
          f"{workers} procesos\n", flush=True)

    t0 = _time.time()
    print("Paso 1/3 · estadísticas diarias de big caps", flush=True)
    stats = load_stats(all_days[0], all_days[-1], workers=workers)
    print("Paso 2/3 · candidatos por combinación", flush=True)
    jobs_by_day: dict[Date, dict[int, list[dict]]] = {d: {} for d in all_days}
    for i, c in enumerate(combos):
        cands = candidates(stats, c.gap, **filters).filter(pl.col("date").is_in(all_days))
        if args.ticker:
            cands = cands.filter(pl.col("ticker").is_in([t.upper() for t in args.ticker]))
        for (d,), g in cands.partition_by("date", as_dict=True).items():
            jobs_by_day[d][i] = g.drop("date").to_dicts()
        print(f"  {c.label:48s} {cands.height:6d} candidatos "
              f"({cands.filter(pl.col('side') == 'short').height} short / "
              f"{cands.filter(pl.col('side') == 'long').height} long)")
    work = [d for d in all_days if jobs_by_day[d]]
    if not work and not args.plot:
        sys.exit("\nNingún candidato: no hay nada que correr")

    print(f"\nPaso 3/3 · pybroker día a día ({len(work)} días con candidatos)", flush=True)
    os.environ["POLARS_MAX_THREADS"] = "1"
    results: dict[int, list[pl.DataFrame]] = {i: [] for i in range(len(combos))}
    errors: list[str] = []
    n_trades = 0
    progress = Progress("py_broker", len(work), "días")
    with ProcessPoolExecutor(max_workers=max(1, min(workers, len(work))),
                             mp_context=mp.get_context("spawn")) as pool:
        futures = [pool.submit(_run_one_day, d, combos, jobs_by_day[d]) for d in work]
        for f in as_completed(futures):
            out, errs = f.result()
            for i, t in out.items():
                results[i].append(t)
                n_trades += len(t)
            errors += errs
            progress.update(trades=f"{n_trades:,}", **({"errores": len(errors)} if errors else {}))

    from strategies.small_caps.py_broker.engine_py_broker import OUTPUT_SCHEMA
    empty = pl.DataFrame(schema={**OUTPUT_SCHEMA, **EXTRA_SCHEMA})
    frames = {i: (pl.concat(ts).sort("date", "ticker", "entry_time") if ts else empty) for i, ts in results.items()}
    rows = []
    if args.date:
        for i, c in enumerate(combos):
            path = write(frames[i], c.result_dir("day") / f"{args.date}_py_broker.parquet")
            rows.append({"strategy": STRATEGY, "params": c.tag, "timeframe": c.timeframe, "date": args.date,
                         **summarize(frames[i])})
            if not frames[i].is_empty():
                print(f"\n{c.label} → {path}")
                print_table(frames[i].select(
                    "ticker", "side", "prev_day_color", pl.col("open_gap_pct").round(2), "pivot_time",
                    "signal_time", "entry_time", "entry_price", pl.col("stop_loss_price").round(4),
                    "exit_time", "exit_price", "exit_reason", pl.col("ret_prct").round(2)))
    else:
        for p in pers:
            for i, c in enumerate(combos):
                t = frames[i].filter(pl.col("date").is_between(p.start, p.end))
                write(t, c.result_dir("backtest") / f"{p.name}_py_broker.parquet")
                rows.append({"window": p.window, "phase": p.phase.upper(), "strategy": STRATEGY,
                             "params": c.tag, "timeframe": c.timeframe, "start": p.start, "end": p.end,
                             "trading_days": len(days_of[p]), **summarize(t)})
        print(f"\nEstadísticas por periodo guardadas en "
              f"{upsert_summary(rows, results_dir(FAMILY) / 'backtest' / 'summary.parquet')}")
    if errors:
        print(f"\n{len(errors)} avisos (primeros 10):")
        for e in errors[:10]:
            print("   ", e)
    print(f"\nResumen ({_time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))
    if args.plot:
        ticker = args.ticker[0].upper()
        note = candidate_note(stats, ticker, args.date, min(c.gap for c in combos), filters)
        print(f"\n{ticker} {args.date}: {note}")
        plot_day(ticker, args.date, combos[0].timeframe, {c.tag: frames[i] for i, c in enumerate(combos)}, note)


if __name__ == "__main__":
    main()
