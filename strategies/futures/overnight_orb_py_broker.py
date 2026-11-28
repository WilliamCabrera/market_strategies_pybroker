"""overnight_orb_py_broker: Opening Range Breakout de la sesión overnight (pybroker, 1 minuto).

Misma idea que orb_py_broker, pero la sesión empieza a las 16:00 y termina a las 03:00 del día
siguiente (apertura de Europa). Pensada para futuros (cotizan casi 24 h); de momento se puede
correr con tickers de los datos de acciones (p. ej. TQQQ), que NO tienen velas entre 20:00 y
04:00: con ellos la salida de las 03:00 se hace al open de las 04:00 (la primera vela que haya).

Sesión del día D (fecha de la sesión = D):
  - Rango: high / low de las velas de 1 minuto entre --range-start (16:00) y --range-start + N,
    N = 5min, 10min, 15min, 30min o 1h (--range, varios a la vez).
  - Señal: la primera vela posterior al rango que CIERRA por encima del high (long) o por debajo
    del low (short). Entrada al OPEN de la vela siguiente. Un solo trade por sesión.
  - Sin hora límite de entrada por defecto (--last-entry HH:MM para ponerla; una hora menor que
    --range-start se entiende del día siguiente, p. ej. 01:00).
  - Stop loss: el otro extremo del rango; salta por TOQUE del low / high (la vela de entrada
    incluida); salida al OPEN de la vela siguiente. Sin take profit.
  - Cierre forzado: al OPEN de la primera vela a partir de --close-time (03:00) del día
    siguiente. Si no hay ninguna vela en las 24 h siguientes (festivo), la sesión no se opera.
  - Viernes: la sesión que empieza el viernes no se opera (no se mantiene el fin de semana).
    Con --hold-weekend se opera y cierra el lunes a las 03:00.

Resultados (mismo formato que el resto, los leen la API y el dashboard):
    strategies/futures/results/backtest/overnight_orb_py_broker/<TICKER>_range<N>[_weekend]/1min/<periodo>_py_broker.parquet
    filas en strategies/futures/results/backtest/summary.parquet
  date = fecha de la sesión (el día del rango de las 16:00), aunque la entrada sea de madrugada.
  previous_day_close / gap_from_prev_day: cierre de la sesión regular de ese día (última vela antes
  de las 16:00) y la entrada respecto a él. Columnas extra: range_minutes, range_high, range_low,
  range_size_pct, signal_time, session_end (hora del cierre forzado de la sesión).

Datos: hoy se leen los ficheros de 1 minuto de acciones (data/us_stocks_sip). Para futuros habrá
que añadir su cargador (mismas columnas: ticker, window_start en hora de Nueva York, OHLCV).

Uso (desde la raíz del proyecto):
    python -m strategies.futures.overnight_orb_py_broker --ticker TQQQ
    python -m strategies.futures.overnight_orb_py_broker --ticker TQQQ --range 15min 1h --phase holdout
    python -m strategies.futures.overnight_orb_py_broker --ticker NQ --close-time 03:00 --hold-weekend
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import sys
import time as _time
from concurrent.futures import ProcessPoolExecutor
from datetime import date as Date, datetime, time, timedelta
from pathlib import Path

import pandas as pd
import polars as pl

from strategies.futures.orb_py_broker import (EXTRA_SCHEMA as ORB_EXTRA, RANGES, _trade_row, load_symbol,
                                              make_exec_fn, parse_hhmm)

STRATEGY = "overnight_orb_py_broker"
FAMILY = "futures"
TIMEFRAME = "1min"
TZ = "America/New_York"
SIGNAL_COLUMNS = ["range_high", "range_low", "sig_ok", "last_hold", "session_id"]
EXTRA_SCHEMA = {**ORB_EXTRA, "session_end": pl.Datetime("ns", TZ)}


def params_tag(ticker: str, range_label: str, hold_weekend: bool) -> str:
    return f"{ticker}_range{range_label}" + ("_weekend" if hold_weekend else "")


def session_end(day: Date, close_time: time, hold_weekend: bool) -> datetime | None:
    """Fin de la sesión que empieza el día `day`: close_time del día hábil siguiente (lunes si
    es viernes y hold_weekend). None = la sesión no se opera (viernes sin hold_weekend, o fin
    de semana)."""
    wd = day.weekday()
    if wd >= 5 or (wd == 4 and not hold_weekend):
        return None
    nxt = day + timedelta(days=3 if wd == 4 else 1)
    return datetime.combine(nxt, close_time)


def prepare_session(bars: pl.DataFrame, day: Date, sid: int, range_start: time, minutes: int,
                    end: datetime, last_entry: datetime | None) -> tuple[pl.DataFrame | None, str | None]:
    """Velas de UNA sesión: del inicio del rango hasta la primera vela >= end (incluida, es la de
    cierre forzado). bars: velas de los días de la sesión, con window_start naive en otra columna."""
    start = datetime.combine(day, range_start)
    range_end = start + timedelta(minutes=minutes)
    ws = pl.col("naive")
    b = bars.filter((ws >= start) & (ws < end + timedelta(days=1))).sort("window_start")
    exit_bars = b.filter(ws >= end)
    if exit_bars.is_empty():
        return None, "sin velas tras el cierre de la sesión (festivo o fin de datos)"
    exit_start = exit_bars["naive"][0]
    b = b.filter(ws <= exit_start)
    if b.filter(ws < range_end).is_empty():
        return None, "sin velas en el rango"
    n = b.height
    if b.filter(ws >= range_end).height < 3:
        return None, "sin velas suficientes tras el rango"
    can_enter = pl.col("naive").shift(-1) < last_entry if last_entry else pl.lit(True)
    rng = b.filter(ws < range_end)
    b = b.with_row_index("_i").with_columns(
        range_high=pl.lit(float(rng["high"].max())),
        range_low=pl.lit(float(rng["low"].min())),
        sig_ok=((ws >= range_end) & (pl.col("_i") <= n - 3) & can_enter.fill_null(False)).cast(pl.Int8),
        last_hold=(pl.col("_i") == n - 2).cast(pl.Int8),
        session_id=pl.lit(sid, pl.Int64),
    ).drop("_i")
    return b, None


def to_pybroker_frame(sessions: list[pl.DataFrame]) -> pd.DataFrame:
    return (pl.concat(sessions)
            .select(date="naive", symbol="ticker", open="open", high="high", low="low", close="close",
                    volume="volume", *SIGNAL_COLUMNS)
            .to_pandas())


def run_range(ticker: str, range_label: str, days: list[Date], range_start: time, close_time: time,
              last_entry: time | None, hold_weekend: bool) -> tuple[pl.DataFrame, list[str]]:
    import pybroker
    from pybroker import PriceType, Strategy, StrategyConfig
    from pybroker.scope import StaticScope

    from strategies.small_caps.daily_stats import trading_calendar
    from strategies.small_caps.engine import RTH_END, day_context
    from strategies.small_caps.py_broker.engine_py_broker import OUTPUT_SCHEMA, check_columns

    schema = {**OUTPUT_SCHEMA, **EXTRA_SCHEMA}
    minutes = RANGES[range_label]
    errors: list[str] = []
    cal = trading_calendar()
    i0, i1 = cal.index(days[0]), cal.index(days[-1])
    raw = load_symbol(ticker, cal[i0: i1 + 4])  # + días siguientes: la sesión termina al día siguiente
    if raw.is_empty():
        return pl.DataFrame(schema=schema), [f"{ticker}: sin datos en los ficheros de 1 minuto"]
    raw = raw.with_columns(naive=pl.col("window_start").dt.replace_time_zone(None))
    ref_close = dict(raw.filter(pl.col("window_start").dt.time() < RTH_END)
                     .group_by("day").agg(pl.col("close").sort_by("window_start").last()).iter_rows())
    by_day = {d: g for (d,), g in raw.partition_by("day", as_dict=True).items()}

    prepared: dict[int, tuple[Date, pl.DataFrame, datetime]] = {}
    for sid, d in enumerate(days):
        end = session_end(d, close_time, hold_weekend)
        if end is None or d not in by_day:
            continue
        le = None
        if last_entry is not None:
            le = datetime.combine(d if last_entry > range_start else d + timedelta(days=1), last_entry)
        span = [by_day[x] for x in by_day if d <= x <= end.date() + timedelta(days=1)]
        p, err = prepare_session(pl.concat(span), d, sid, range_start, minutes, end, le)
        if p is None:
            errors.append(f"{ticker} sesión {d}: {err}")
            continue
        prepared[sid] = (d, p, end)
    if not prepared:
        return pl.DataFrame(schema=schema), errors

    pybroker.disable_progress_bar()
    pybroker.disable_logging()
    pybroker.unregister_columns(sorted(StaticScope.instance().custom_data_cols))
    pybroker.register_columns(SIGNAL_COLUMNS)
    config = StrategyConfig(initial_cash=10_000_000, round_fill_price=False, round_test_result=False,
                            exit_on_last_bar=True, exit_cover_fill_price=PriceType.CLOSE,
                            exit_sell_fill_price=PriceType.CLOSE)
    frames = [p for _, p, _ in prepared.values()]
    journal: dict = {}
    strategy = Strategy(to_pybroker_frame(frames),
                        start_date=min(f["naive"].min() for f in frames),
                        end_date=max(f["naive"].max() for f in frames), config=config)
    strategy.add_execution(make_exec_fn(journal, session_of=lambda ctx: int(ctx.session_id[-1])), [ticker])
    result = strategy.backtest()
    if result is None or result.trades.empty:
        return pl.DataFrame(schema=schema), errors

    # sesión de cada vela de entrada
    sid_of = {ts: sid for sid, (_, p, _) in prepared.items() for ts in p["naive"].to_list()}
    rows = []
    for tr in result.trades.reset_index().itertuples(index=False):
        sid = sid_of[pd.Timestamp(tr.entry_date).to_pydatetime()]
        d, bars, end = prepared[sid]
        row = _trade_row(tr, journal.get(pd.Timestamp(tr.entry_date), {}), bars, bars, ref_close.get(d),
                         minutes, day_context(by_day[d]))
        row.update(strategy=STRATEGY, date=d,
                   session_end=bars.filter(pl.col("last_hold").shift(1) == 1)["window_start"][0])
        rows.append(row)
    return check_columns(pl.DataFrame(rows, schema=schema).sort("entry_time")), errors


def _worker(args):
    import os
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    ticker, label, days, range_start, close_time, last_entry, hold_weekend = args
    trades, errors = run_range(ticker, label, days, range_start, close_time, last_entry, hold_weekend)
    return label, trades, errors


def main():
    from strategies.results import results_dir
    from strategies.small_caps.pipeline import print_table, summarize, tradable_days, write
    from strategies.small_caps.pipeline import upsert_summary
    from strategies.small_caps.walk_forward import DEFAULT_PLAN, PHASES, load_plan, periods

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", required=True, help="activo a tradear (p. ej. TQQQ)")
    ap.add_argument("--range", nargs="+", choices=list(RANGES), default=list(RANGES), dest="ranges",
                    help="duración del rango (por defecto, todas)")
    ap.add_argument("--range-start", type=parse_hhmm, default=time(16, 0),
                    help="inicio del rango, hora de Nueva York (defecto 16:00)")
    ap.add_argument("--close-time", type=parse_hhmm, default=time(3, 0),
                    help="cierre forzado del día siguiente: open de la primera vela desde esta hora (defecto 03:00)")
    ap.add_argument("--last-entry", type=parse_hhmm, default=None,
                    help="sin entradas desde esta hora (defecto: sin límite). Menor que --range-start = día siguiente")
    ap.add_argument("--hold-weekend", action="store_true",
                    help="operar también la sesión del viernes (cierra el lunes a --close-time)")
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--phase", choices=PHASES, default="all")
    ap.add_argument("--windows", nargs="+", metavar="ID")
    ap.add_argument("--workers", type=int, default=len(RANGES), help="rangos en paralelo")
    args = ap.parse_args()

    ticker = args.ticker.upper()
    if args.close_time >= args.range_start:
        ap.error("--close-time es del día siguiente: debe ser anterior a --range-start (p. ej. 03:00)")
    tradable = tradable_days()
    pers = periods(load_plan(args.plan), args.phase, tradable[-1], args.windows)
    days_of = {p: [d for d in tradable if p.start <= d <= p.end] for p in pers}
    all_days = sorted({d for ds in days_of.values() for d in ds})
    if not all_days:
        sys.exit("Los periodos elegidos no tienen días descargados")
    print(f"Overnight ORB py_broker · {ticker} · rangos {', '.join(args.ranges)} desde "
          f"{args.range_start:%H:%M} · cierre {args.close_time:%H:%M} del día siguiente · "
          f"última entrada {args.last_entry.strftime('%H:%M') if args.last_entry else 'sin límite'} · "
          f"viernes {'sí (hasta el lunes)' if args.hold_weekend else 'no'} · fase {args.phase.upper()} · "
          f"{len(pers)} periodos · {len(all_days)} días\n", flush=True)

    t0 = _time.time()
    jobs = [(ticker, r, all_days, args.range_start, args.close_time, args.last_entry, args.hold_weekend)
            for r in args.ranges]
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
        tag = params_tag(ticker, label, args.hold_weekend)
        out_dir = results_dir(FAMILY) / "backtest" / STRATEGY / tag / TIMEFRAME
        for p in pers:
            t = results[label].filter(pl.col("date").is_between(p.start, p.end))
            write(t, out_dir / f"{p.name}_py_broker.parquet")
            rows.append({"window": p.window, "phase": p.phase.upper(), "strategy": STRATEGY, "params": tag,
                         "timeframe": TIMEFRAME, "start": p.start, "end": p.end,
                         "trading_days": len(days_of[p]), **summarize(t)})
        print(f"  {tag}: {out_dir}")
    print(f"\nEstadísticas por periodo guardadas en "
          f"{upsert_summary(rows, results_dir(FAMILY) / 'backtest' / 'summary.parquet')}")
    if errors:
        print(f"{len(errors)} sesiones sin operar (primeras 10):")
        for e in errors[:10]:
            print("   ", e)
    print(f"\nResumen ({_time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))


if __name__ == "__main__":
    main()
