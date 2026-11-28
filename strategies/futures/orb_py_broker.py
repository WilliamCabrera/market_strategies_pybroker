"""orb_py_broker: Opening Range Breakout con pybroker sobre UN activo que se pasa por parámetro.

Pensada para futuros; mientras no haya datos de futuros se usa cualquier ticker de los datos de
acciones (p. ej. TQQQ). Siempre con velas de 1 minuto, así el rango se mide con la duración que
se pida.

Reglas (sin lookahead, 1 acción/contrato; el sizing lo hace equity_py_broker):
  - Rango: high / low de las velas de 1 minuto entre --range-start (09:30 ET) y
    --range-start + N, con N = 5min, 10min, 15min, 30min o 1h (--range, varios a la vez).
  - Señal: la primera vela de 1 minuto posterior al rango que CIERRA por encima del high del
    rango (long) o por debajo del low (short).
  - Entrada: al OPEN de la vela siguiente. Un solo trade por día (long o short, el primero).
    No se abren trades a partir de --last-entry (13:00 ET): la vela de entrada tiene que empezar
    antes de esa hora; una ruptura posterior no opera.
  - Stop loss: el otro extremo del rango (low si long, high si short). Salta cuando el low / high
    de una vela lo TOCA (la de entrada incluida); salida al OPEN de la vela siguiente.
  - Sin take profit. Cierre forzado al OPEN de la vela de --close-time (15:59 ET; 12:59 los días
    de cierre anticipado de la bolsa de EE. UU.: 3 jul, viernes tras Acción de Gracias, 24 dic).
  - Si no hay señal antes del cierre, no hay trade ese día.

Resultados (mismo formato que las estrategias de small caps, así los lee el dashboard / la API):
    strategies/futures/results/backtest/orb_py_broker/<TICKER>_range<N>/1min/<periodo>_py_broker.parquet
    filas en strategies/futures/results/backtest/summary.parquet
  Periodos: los del plan walk-forward (config/walk_forward.toml): W01_IS_..., W01_OOS_..., HOLDOUT.
  Además de las columnas de siempre (OUTPUT_SCHEMA) cada trade trae range_minutes, range_high,
  range_low, range_size_pct y signal_time.

Uso (desde la raíz del proyecto):
    python -m strategies.futures.orb_py_broker --ticker TQQQ                       # todos los rangos
    python -m strategies.futures.orb_py_broker --ticker TQQQ --range 5min 15min 1h
    python -m strategies.futures.orb_py_broker --ticker TQQQ --range 30min --phase holdout
    python -m strategies.futures.orb_py_broker --ticker ES --range-start 09:30 --close-time 15:59
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import sys
import time as _time
from concurrent.futures import ProcessPoolExecutor
from datetime import date as Date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd
import polars as pl

STRATEGY = "orb_py_broker"
FAMILY = "futures"           # resultados en strategies/futures/results/
TIMEFRAME = "1min"
RANGES = {"5min": 5, "10min": 10, "15min": 15, "30min": 30, "1h": 60}
SIGNAL_COLUMNS = ["range_high", "range_low", "sig_ok", "last_hold"]
EXTRA_SCHEMA = {
    "range_minutes": pl.Int64,
    "range_high": pl.Float64,
    "range_low": pl.Float64,
    "range_size_pct": pl.Float64,        # (high - low) / low del rango, %
    "signal_time": pl.Datetime("ns", "America/New_York"),  # inicio de la vela que cerró fuera del rango
}


def params_tag(ticker: str, range_label: str) -> str:
    return f"{ticker}_range{range_label}"


def parse_hhmm(s: str) -> time:
    return datetime.strptime(s, "%H:%M").time()


# --------------------------------------------------------------------------- calendario

def thanksgiving(year: int) -> Date:
    nov1 = Date(year, 11, 1)
    return nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)  # 4º jueves de noviembre


def early_close(d: Date) -> bool:
    """Días de cierre a las 13:00 de la bolsa de EE. UU. (los que caen en día hábil)."""
    if d.weekday() >= 5:
        return False
    return ((d.month, d.day) == (7, 3) and d.weekday() <= 3        # 4 jul de martes a viernes
            or d == thanksgiving(d.year) + timedelta(days=1)
            or (d.month, d.day) == (12, 24))


# --------------------------------------------------------------------------- datos

def load_symbol(ticker: str, days: list[Date]) -> pl.DataFrame:
    """Velas de 1 minuto (todas las horas) de `ticker` en `days`, con window_end y day."""
    from strategies.small_caps.engine import day_file
    files = [day_file(d) for d in days if day_file(d).exists()]
    if not files:
        return pl.DataFrame()
    return (
        pl.scan_parquet(files)
        .filter(pl.col("ticker") == ticker)
        .select("ticker", "window_start", "open", "high", "low", "close", "volume")
        .collect()
        .sort("window_start")
        .with_columns(window_end=pl.col("window_start") + pl.duration(minutes=1),
                      day=pl.col("window_start").dt.date())
    )


def previous_closes(bars: pl.DataFrame) -> dict[Date, float]:
    """{día: cierre de la sesión regular (última vela antes de 16:00) del día anterior con datos}."""
    from strategies.small_caps.engine import RTH_END
    closes = (bars.filter(pl.col("window_start").dt.time() < RTH_END)
              .group_by("day").agg(pl.col("close").last()).sort("day"))
    return dict(zip(closes["day"][1:].to_list(), closes["close"][:-1].to_list()))


def prepare_day(day_bars: pl.DataFrame, day: Date, range_start: time, minutes: int,
                close_time: time, last_entry: time = time(13, 0)) -> pl.DataFrame | None:
    """Velas de UN día entre range_start y el cierre forzado + columnas de señal.

    La última vela es la de cierre forzado (su open es la salida eod); la penúltima es
    last_hold (la última con la posición abierta). Una señal solo vale si la entrada (vela
    siguiente) se llena antes de last_hold, así entrada y salida siempre son del mismo día, y
    si esa vela de entrada empieza antes de last_entry.
    None si el día no tiene velas del rango o no quedan velas tras él."""
    close_t = time(12, 59) if early_close(day) and close_time > time(12, 59) else close_time
    start_dt = datetime.combine(day, range_start)
    range_end = (start_dt + timedelta(minutes=minutes)).time()
    t = pl.col("window_start").dt.time()
    b = day_bars.filter((t >= range_start) & (t <= close_t)).sort("window_start")
    rng = b.filter(t < range_end)
    if rng.is_empty():
        return None
    after = b.filter(t >= range_end)
    if after.height < 3:
        return None
    n = b.height
    return b.with_row_index("_i").with_columns(
        range_high=pl.lit(float(rng["high"].max())),
        range_low=pl.lit(float(rng["low"].min())),
        sig_ok=((t >= range_end) & (pl.col("_i") <= n - 3)
                & (pl.col("window_start").shift(-1).dt.time() < last_entry).fill_null(False)).cast(pl.Int8),
        last_hold=(pl.col("_i") == n - 2).cast(pl.Int8),
    ).drop("_i")


def to_pybroker_frame(days: list[pl.DataFrame]) -> pd.DataFrame:
    return (
        pl.concat(days)
        .select(date=pl.col("window_start").dt.replace_time_zone(None), symbol="ticker",
                open="open", high="high", low="low", close="close", volume="volume",
                range_high="range_high", range_low="range_low", sig_ok="sig_ok", last_hold="last_hold")
        .to_pandas()
    )


# --------------------------------------------------------------------------- pybroker

def make_exec_fn(journal: dict, session_of: Callable | None = None) -> Callable:
    """journal[entry_time naive] = lado, stop, rango, vela de señal y motivo/vela de la salida.

    session_of(ctx): clave de la sesión para la regla de un trade por sesión (por defecto, el día
    de la vela; el ORB overnight usa su columna session_id porque la sesión cruza medianoche)."""
    session_of = session_of or (lambda ctx: ctx.dt.date())
    from pybroker import ExecContext, PriceType

    def exec_fn(ctx: ExecContext) -> None:
        s = ctx.session
        pos = ctx.long_pos() or ctx.short_pos()
        if pos is not None:
            t = s.get("open")
            if t is None:  # primera vela con la posición: la entrada se llenó en este open
                t = {**s["pending"], "entry_price": float(pos.entries[0].price),
                     "exit_reason": None, "exit_signal_time": None}
                s["open"] = t
                journal[pd.Timestamp(ctx.dt)] = t
            if t["exit_reason"] is not None:
                return  # salida ya enviada: se llena al open de la vela siguiente
            long = t["side"] == "long"
            hit_stop = float(ctx.low[-1]) <= t["stop"] if long else float(ctx.high[-1]) >= t["stop"]
            if hit_stop or ctx.last_hold[-1] == 1:
                t["exit_reason"] = "stop_loss" if hit_stop else "eod"
                t["exit_signal_time"] = pd.Timestamp(ctx.dt)
                if long:
                    ctx.sell_all_shares()
                    ctx.sell_fill_price = PriceType.OPEN
                else:
                    ctx.cover_all_shares()
                    ctx.cover_fill_price = PriceType.OPEN
            return

        s["open"] = None
        day = session_of(ctx)
        if s.get("traded_day") == day or ctx.sig_ok[-1] != 1:
            return
        close, hi, lo = float(ctx.close[-1]), float(ctx.range_high[-1]), float(ctx.range_low[-1])
        if close > hi:
            side, stop = "long", lo
            ctx.buy_shares = 1
            ctx.buy_fill_price = PriceType.OPEN
        elif close < lo:
            side, stop = "short", hi
            ctx.sell_shares = 1
            ctx.sell_fill_price = PriceType.OPEN
        else:
            return
        s["traded_day"] = day
        s["pending"] = {"side": side, "stop": stop, "range_high": hi, "range_low": lo,
                        "signal_time": pd.Timestamp(ctx.dt)}

    exec_fn.__name__ = STRATEGY
    return exec_fn


def run_range(ticker: str, range_label: str, days: list[Date], range_start: time,
              close_time: time, last_entry: time = time(13, 0)) -> tuple[pl.DataFrame, list[str]]:
    """Corre el ORB de un rango sobre todos los `days` (un único backtest de pybroker)."""
    import pybroker
    from pybroker import PriceType, Strategy, StrategyConfig

    from strategies.small_caps.engine import day_context
    from strategies.small_caps.py_broker.engine_py_broker import OUTPUT_SCHEMA, check_columns

    schema = {**OUTPUT_SCHEMA, **EXTRA_SCHEMA}
    minutes = RANGES[range_label]
    errors: list[str] = []
    # el día anterior al primero hace falta para su previous_day_close
    from strategies.small_caps.daily_stats import trading_calendar
    cal = trading_calendar()
    first = cal.index(days[0])
    raw = load_symbol(ticker, cal[max(0, first - 1): cal.index(days[-1]) + 1])
    if raw.is_empty():
        return pl.DataFrame(schema=schema), [f"{ticker}: sin datos en los ficheros de 1 minuto"]
    pdc = previous_closes(raw)
    by_day = {d: g for (d,), g in raw.partition_by("day", as_dict=True).items()}

    prepared: dict[Date, pl.DataFrame] = {}
    for d in days:
        g = by_day.get(d)
        p = prepare_day(g, d, range_start, minutes, close_time, last_entry) if g is not None else None
        if p is None:
            errors.append(f"{ticker} {d}: sin velas del rango o tras él")
            continue
        prepared[d] = p
    if not prepared:
        return pl.DataFrame(schema=schema), errors

    pybroker.disable_progress_bar()
    pybroker.disable_logging()
    from pybroker.scope import StaticScope
    pybroker.unregister_columns(sorted(StaticScope.instance().custom_data_cols))
    pybroker.register_columns(SIGNAL_COLUMNS)
    config = StrategyConfig(initial_cash=10_000_000, round_fill_price=False, round_test_result=False,
                            exit_on_last_bar=True, exit_cover_fill_price=PriceType.CLOSE,
                            exit_sell_fill_price=PriceType.CLOSE)
    journal: dict = {}
    strategy = Strategy(to_pybroker_frame(list(prepared.values())),
                        start_date=datetime.combine(min(prepared), time.min),
                        end_date=datetime.combine(max(prepared), time.max), config=config)
    strategy.add_execution(make_exec_fn(journal), [ticker])
    result = strategy.backtest()
    if result is None or result.trades.empty:
        return pl.DataFrame(schema=schema), errors

    rows = []
    for tr in result.trades.reset_index().itertuples(index=False):
        entry_ts = pd.Timestamp(tr.entry_date)
        d = entry_ts.date()
        rows.append(_trade_row(tr, journal.get(entry_ts, {}), prepared[d], by_day[d], pdc.get(d),
                               minutes, day_context(by_day[d])))
    trades = pl.DataFrame(rows, schema=schema).sort("entry_time")
    return check_columns(trades), errors


def _trade_row(tr, t: dict, bars: pl.DataFrame, full_day: pl.DataFrame, previous_day_close: float | None,
               minutes: int, context: dict) -> dict:
    from strategies.small_caps.engine import make_trade

    naive = bars.with_columns(naive=pl.col("window_start").dt.replace_time_zone(None))
    entry_ts, exit_ts = pd.Timestamp(tr.entry_date), pd.Timestamp(tr.exit_date)
    entry_bar = naive.filter(pl.col("naive") == entry_ts.to_pydatetime())
    exit_bar = naive.filter(pl.col("naive") == exit_ts.to_pydatetime())
    entry_time = entry_bar["window_start"][0]
    # salida en la misma vela de la señal = exit_on_last_bar al close (no debería pasar)
    exit_time = (exit_bar["window_end"][0] if t.get("exit_signal_time") == exit_ts
                 else exit_bar["window_start"][0])
    entry_price, exit_price = float(tr.entry), float(tr.exit)
    side = t.get("side") or tr.type
    long = side == "long"
    stop = t.get("stop")
    held = bars.filter((pl.col("window_start") >= entry_time) & (pl.col("window_start") < exit_time))
    highs = [entry_price, exit_price, *held["high"].to_list()]
    lows = [entry_price, exit_price, *held["low"].to_list()]
    worst, best = (min(lows), max(highs)) if long else (max(highs), min(lows))
    ret = exit_price - entry_price if long else entry_price - exit_price
    hi, lo = t.get("range_high"), t.get("range_low")
    sig = t.get("signal_time")
    sig_time = (naive.filter(pl.col("naive") == sig.to_pydatetime())["window_start"][0]
                if sig is not None else None)

    row = make_trade(
        strategy=STRATEGY,
        ticker=tr.symbol,
        date=entry_time.date(),
        side=side,
        previous_day_close=previous_day_close,
        gap_percentage=None,
        gap_from_prev_day=(entry_price / previous_day_close - 1) * 100 if previous_day_close else None,
        entry_time=entry_time,
        entry_price=entry_price,
        stop_loss_price=stop,
        take_profit_price=None,
        exit_time=exit_time,
        exit_price=exit_price,
        exit_reason=t.get("exit_reason") or "eod",
        volume=float(full_day.filter(pl.col("window_start") < entry_time)["volume"].sum()),
        MAE=abs(worst - entry_price) / entry_price * 100,
        MFE=abs(best - entry_price) / entry_price * 100,
        risk_prct=abs(entry_price - stop) / entry_price * 100 if stop is not None else None,
        target_prct=None,
        **context,
    )
    row["return"] = float(ret)
    row["ret_prct"] = float(ret / entry_price * 100)
    row.update(
        stop_mode="touch", pb_trade_id=int(tr.id), pb_type=tr.type, pb_shares=float(tr.shares),
        pb_entry=entry_price, pb_exit=exit_price, pb_pnl=float(tr.pnl), pb_return_pct=float(tr.return_pct),
        pb_agg_pnl=float(tr.agg_pnl), pb_bars=int(tr.bars), pb_pnl_per_bar=float(tr.pnl_per_bar),
        pb_stop=None, pb_mae=float(tr.mae), pb_mfe=float(tr.mfe),
        range_minutes=minutes, range_high=hi, range_low=lo,
        range_size_pct=(hi / lo - 1) * 100 if hi and lo else None, signal_time=sig_time,
    )
    return row


def _worker(args):
    ticker, label, days, range_start, close_time, last_entry = args
    import os
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    trades, errors = run_range(ticker, label, days, range_start, close_time, last_entry)
    return label, trades, errors


# --------------------------------------------------------------------------- CLI

def main():
    from strategies.small_caps.pipeline import print_table, summarize, tradable_days, write
    from strategies.small_caps.pipeline import upsert_summary
    from strategies.results import results_dir
    from strategies.small_caps.walk_forward import DEFAULT_PLAN, PHASES, load_plan, periods

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", required=True, help="activo a tradear (p. ej. TQQQ)")
    ap.add_argument("--range", nargs="+", choices=list(RANGES), default=list(RANGES), dest="ranges",
                    help="duración del rango de apertura (por defecto, todas)")
    ap.add_argument("--range-start", type=parse_hhmm, default=time(9, 30),
                    help="inicio del rango, hora de Nueva York (defecto 09:30)")
    ap.add_argument("--close-time", type=parse_hhmm, default=time(15, 59),
                    help="cierre forzado: salida al open de la vela de esta hora (defecto 15:59)")
    ap.add_argument("--last-entry", type=parse_hhmm, default=time(13, 0),
                    help="no se abren trades desde esta hora: la entrada debe ser antes (defecto 13:00)")
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--phase", choices=PHASES, default="all")
    ap.add_argument("--windows", nargs="+", metavar="ID")
    ap.add_argument("--workers", type=int, default=len(RANGES), help="rangos en paralelo")
    args = ap.parse_args()

    ticker = args.ticker.upper()
    if args.close_time <= args.range_start:
        ap.error("--close-time debe ser posterior a --range-start")
    if not args.range_start < args.last_entry <= args.close_time:
        ap.error("--last-entry debe estar entre --range-start y --close-time")
    tradable = tradable_days()
    pers = periods(load_plan(args.plan), args.phase, tradable[-1], args.windows)
    days_of = {p: [d for d in tradable if p.start <= d <= p.end] for p in pers}
    all_days = sorted({d for ds in days_of.values() for d in ds})
    if not all_days:
        sys.exit("Los periodos elegidos no tienen días descargados")
    print(f"ORB py_broker · {ticker} · rangos {', '.join(args.ranges)} desde {args.range_start:%H:%M} · "
          f"última entrada antes de {args.last_entry:%H:%M} · cierre {args.close_time:%H:%M} · fase {args.phase.upper()} · {len(pers)} periodos · "
          f"{len(all_days)} días\n", flush=True)

    t0 = _time.time()
    jobs = [(ticker, r, all_days, args.range_start, args.close_time, args.last_entry) for r in args.ranges]
    results: dict[str, pl.DataFrame] = {}
    errors: list[str] = []
    with ProcessPoolExecutor(max_workers=max(1, min(args.workers, len(jobs))),
                             mp_context=mp.get_context("spawn")) as pool:
        for label, trades, errs in pool.map(_worker, jobs):
            results[label] = trades
            errors += errs
            print(f"  rango {label:>5}: {len(trades):5d} trades ({_time.time() - t0:.0f}s)", flush=True)

    rows = []
    for label in args.ranges:
        tag = params_tag(ticker, label)
        out_dir = results_dir(FAMILY) / "backtest" / STRATEGY / tag / TIMEFRAME
        for p in pers:
            t = results[label].filter(pl.col("date").is_between(p.start, p.end))
            write(t, out_dir / f"{p.name}_py_broker.parquet")
            rows.append({"window": p.window, "phase": p.phase.upper(), "strategy": STRATEGY, "params": tag,
                         "timeframe": TIMEFRAME, "start": p.start, "end": p.end,
                         "trading_days": len(days_of[p]), **summarize(t)})
        print(f"  {tag}: {out_dir}")
    print(f"\nEstadísticas por periodo guardadas en {upsert_summary(rows, results_dir(FAMILY) / "backtest" / "summary.parquet")}")
    if errors:
        print(f"{len(errors)} días sin operar por falta de datos (primeros 10):")
        for e in errors[:10]:
            print("   ", e)
    print(f"\nResumen ({_time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))


if __name__ == "__main__":
    main()
