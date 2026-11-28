"""noise_band_py_broker: momentum intradía con banda de ruido alrededor del open (pybroker, 1 minuto).

Idea (Zarattini, Aziz y Barbon, "Beat the Market: An Effective Intraday Momentum Strategy"):
lo que el precio se mueve dentro de su movimiento habitual desde el open es ruido; salir de esa
banda es momentum.

Banda (para cada minuto t de la sesión regular, de 09:30 a 15:59):
  - move_d(t) = |close(t) / open(09:30) - 1| de cada día d.
  - sigma(t)  = media de move(t) de los --lookback días ANTERIORES con datos (14 por defecto;
                el día actual no entra: sin lookahead). Solo se opera un día si tiene al menos
                `lookback` días previos con datos (el primer trade es como pronto el día 15).
  - Gap overnight: la banda arranca en el cierre de ayer.
        banda superior(t) = max(open, cierre previo) * (1 + sigma(t))
        banda inferior(t) = min(open, cierre previo) * (1 - sigma(t))

Reglas (sin lookahead, 1 acción, un solo trade abierto a la vez):
  - Checks cada 30 min desde las 10:00 (10:00, 10:30, ..., 15:30). En el check de HH:MM se mira
    la vela de 1 minuto anterior (la que termina a HH:MM).
  - Entrada (--entry touch, defecto): si su high TOCA la banda superior → long; si su low TOCA la
    inferior → short (las dos a la vez = sin trade). Con --entry close se usa el close (paper).
    La orden se llena al OPEN de la vela siguiente (la de HH:MM).
  - Salida (--exit minute, defecto): en CADA minuto, por toque, cuando el precio vuelve dentro de
    la banda o cruza el VWAP: long sale si low <= max(banda superior, VWAP); short si
    high >= min(banda inferior, VWAP). La vela de entrada cuenta. Salida al OPEN de la vela
    siguiente. El VWAP es el de la sesión hasta la vela ANTERIOR (conocido al empezar la vela).
    Con --exit check solo se revisa en los checks de 30 min y con el close (paper).
  - Re-entrada: tras cerrar, cualquier check posterior puede abrir otro trade (en cualquier sentido).
  - Sin hora límite de entrada (último check 15:30). Siempre plano al cierre: salida al OPEN de la
    vela de --close-time (15:59; 12:59 los días de cierre anticipado de la bolsa de EE. UU.).

Resultados (mismo formato que el resto, así los leen la API y el dashboard):
    strategies/futures/results/backtest/noise_band_py_broker/<TICKER>_lb<N>[_entryclose][_exitcheck]/1min/<periodo>_py_broker.parquet
    filas en strategies/futures/results/backtest/summary.parquet
  Columnas extra por trade: lookback_days, sigma_pct, upper_band, lower_band, day_open,
  vwap_at_entry, signal_time, exit_stop, entry_mode, exit_mode.
  exit_reason: band (volvió dentro de la banda) | vwap (cruzó el VWAP) | eod.
  stop_loss_price = stop inicial (max/min de banda y VWAP en la vela de entrada).

Uso (desde la raíz del proyecto):
    python -m strategies.futures.noise_band_py_broker --ticker TQQQ
    python -m strategies.futures.noise_band_py_broker --ticker TQQQ --lookback 14 20 --phase holdout
    python -m strategies.futures.noise_band_py_broker --ticker TQQQ --entry close --exit check   # como el paper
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

from strategies.futures.orb_py_broker import early_close, load_symbol, parse_hhmm, previous_closes

STRATEGY = "noise_band_py_broker"
FAMILY = "futures"
TIMEFRAME = "1min"
TZ = "America/New_York"
RTH_START = time(9, 30)
ENTRY_MODES = ("touch", "close")
EXIT_MODES = ("minute", "check")
SIGNAL_COLUMNS = ["upper", "lower", "vwap_prev", "sigma", "check", "entry_ok", "last_hold"]
EXTRA_SCHEMA = {
    "lookback_days": pl.Int64,
    "sigma_pct": pl.Float64,             # sigma del minuto de la señal, %
    "upper_band": pl.Float64,            # bandas en la vela de la señal
    "lower_band": pl.Float64,
    "day_open": pl.Float64,              # open de la vela de 09:30
    "vwap_at_entry": pl.Float64,         # VWAP de la sesión hasta la vela anterior a la entrada
    "signal_time": pl.Datetime("ns", TZ),  # inicio de la vela del check que dio la señal
    "exit_stop": pl.Float64,             # nivel (banda o VWAP) que cerró el trade; null = eod
    "entry_mode": pl.Utf8,               # touch | close
    "exit_mode": pl.Utf8,                # minute | check
}


def params_tag(ticker: str, lookback: int, entry: str, exit_: str) -> str:
    return (f"{ticker}_lb{lookback}" + ("_entryclose" if entry == "close" else "")
            + ("_exitcheck" if exit_ == "check" else ""))


def check_times(first: time, last: time, every: int) -> set[time]:
    out, t = set(), datetime.combine(Date.today(), first)
    while t.time() <= last:
        out.add(t.time())
        t += timedelta(minutes=every)
    return out


# --------------------------------------------------------------------------- banda

def sigma_table(rth: pl.DataFrame, lookback: int) -> tuple[pl.DataFrame, dict[Date, float], dict[Date, int]]:
    """sigma(día, minuto) con los `lookback` días anteriores; open de cada día y nº de días previos.

    rth: velas 09:30-15:59 de todos los días cargados. Los días sin vela de 09:30 no tienen open:
    no se operan ni cuentan para la media."""
    t = pl.col("window_start").dt.time()
    opens = rth.filter(t == RTH_START).select("day", day_open="open")
    days = opens["day"].to_list()
    moves = (rth.join(opens, on="day")
             .select("day", minute=t, move=(pl.col("close") / pl.col("day_open") - 1).abs()))
    minutes = rth.select(minute=t).unique()
    grid = (pl.DataFrame({"day": days}).with_row_index("day_idx").join(minutes, how="cross")
            .join(moves, on=["day", "minute"], how="left").sort("minute", "day"))
    prev = lambda e: e.shift(1).rolling_sum(lookback, min_samples=1).over("minute")
    sig = grid.with_columns(
        sigma=prev(pl.col("move").fill_null(0)) / prev(pl.col("move").is_not_null().cast(pl.Int64)))
    return (sig.select("day", "minute", "sigma"), dict(zip(days, opens["day_open"].to_list())),
            dict(zip(days, range(len(days)))))


def prepare_day(rth_day: pl.DataFrame, sigma: pl.DataFrame, day: Date, day_open: float,
                prev_close: float | None, close_time: time, checks: set[time]) -> pl.DataFrame | None:
    """Velas de UN día (09:30 → cierre forzado) con bandas, VWAP previo y marcas de check.
    Última vela = la de cierre forzado; penúltima = last_hold. Entradas solo si se llenan antes
    de last_hold (entry_ok)."""
    close_t = time(12, 59) if early_close(day) and close_time > time(12, 59) else close_time
    t = pl.col("window_start").dt.time()
    b = rth_day.filter(t <= close_t).sort("window_start")
    if b.height < 3:
        return None
    hi_ref = max(day_open, prev_close) if prev_close else day_open
    lo_ref = min(day_open, prev_close) if prev_close else day_open
    n = b.height
    tp = (pl.col("high") + pl.col("low") + pl.col("close")) / 3
    b = (b.with_row_index("_i")
         .join(sigma.filter(pl.col("day") == day).drop("day"), left_on=t, right_on="minute", how="left")
         .sort("window_start")
         .with_columns(vwap=(tp * pl.col("volume")).cum_sum() / pl.col("volume").cum_sum())
         .with_columns(
             upper=hi_ref * (1 + pl.col("sigma")),
             lower=lo_ref * (1 - pl.col("sigma")),
             vwap_prev=pl.col("vwap").shift(1).fill_null(day_open),
             check=pl.col("window_end").dt.time().is_in(list(checks)).cast(pl.Int8),
             entry_ok=(pl.col("_i") <= n - 3).cast(pl.Int8),
             last_hold=(pl.col("_i") == n - 2).cast(pl.Int8))
         .drop("_i", "vwap"))
    if b["sigma"].null_count() == b.height:
        return None
    return b.with_columns(pl.col("sigma").fill_null(strategy="forward"),
                          pl.col("upper").fill_null(strategy="forward"),
                          pl.col("lower").fill_null(strategy="forward"))


def to_pybroker_frame(days: list[pl.DataFrame]) -> pd.DataFrame:
    return (pl.concat(days)
            .select(date=pl.col("window_start").dt.replace_time_zone(None), symbol="ticker",
                    open="open", high="high", low="low", close="close", volume="volume",
                    *SIGNAL_COLUMNS)
            .to_pandas())


# --------------------------------------------------------------------------- pybroker

def make_exec_fn(entry_mode: str, exit_mode: str, journal: dict) -> Callable:
    from pybroker import ExecContext, PriceType

    def exec_fn(ctx: ExecContext) -> None:
        s = ctx.session
        pos = ctx.long_pos() or ctx.short_pos()
        upper, lower, vw = float(ctx.upper[-1]), float(ctx.lower[-1]), float(ctx.vwap_prev[-1])
        if pos is not None:
            t = s.get("open")
            if t is None:  # primera vela con la posición: entrada llenada en este open
                long = s["pending"]["side"] == "long"
                t = {**s["pending"], "entry_price": float(pos.entries[0].price),
                     "init_stop": max(upper, vw) if long else min(lower, vw), "vwap_at_entry": vw,
                     "exit_reason": None, "exit_signal_time": None, "exit_stop": None}
                s["open"] = t
                journal[pd.Timestamp(ctx.dt)] = t
            if t["exit_reason"] is not None:
                return
            long = t["side"] == "long"
            stop = max(upper, vw) if long else min(lower, vw)
            if exit_mode == "minute":
                hit = float(ctx.low[-1]) <= stop if long else float(ctx.high[-1]) >= stop
            else:
                c = float(ctx.close[-1])
                hit = ctx.check[-1] == 1 and (c <= stop if long else c >= stop)
            if hit or ctx.last_hold[-1] == 1:
                if hit:
                    band_binds = upper >= vw if long else lower <= vw
                    t["exit_reason"], t["exit_stop"] = ("band" if band_binds else "vwap"), stop
                else:
                    t["exit_reason"] = "eod"
                t["exit_signal_time"] = pd.Timestamp(ctx.dt)
                if long:
                    ctx.sell_all_shares()
                    ctx.sell_fill_price = PriceType.OPEN
                else:
                    ctx.cover_all_shares()
                    ctx.cover_fill_price = PriceType.OPEN
            return

        s["open"] = None
        if ctx.check[-1] != 1 or ctx.entry_ok[-1] != 1:
            return
        if entry_mode == "touch":
            up, down = float(ctx.high[-1]) >= upper, float(ctx.low[-1]) <= lower
        else:
            up, down = float(ctx.close[-1]) > upper, float(ctx.close[-1]) < lower
        if up == down:  # ninguna o las dos bandas: sin señal
            return
        if up:
            ctx.buy_shares = 1
            ctx.buy_fill_price = PriceType.OPEN
        else:
            ctx.sell_shares = 1
            ctx.sell_fill_price = PriceType.OPEN
        s["pending"] = {"side": "long" if up else "short", "upper": upper, "lower": lower,
                        "sigma": float(ctx.sigma[-1]), "signal_time": pd.Timestamp(ctx.dt)}

    exec_fn.__name__ = STRATEGY
    return exec_fn


def run_lookback(ticker: str, lookback: int, days: list[Date], close_time: time, checks: set[time],
                 entry_mode: str, exit_mode: str) -> tuple[pl.DataFrame, list[str]]:
    import pybroker
    from pybroker import PriceType, Strategy, StrategyConfig
    from pybroker.scope import StaticScope

    from strategies.small_caps.daily_stats import trading_calendar
    from strategies.small_caps.engine import day_context
    from strategies.small_caps.py_broker.engine_py_broker import OUTPUT_SCHEMA, check_columns

    schema = {**OUTPUT_SCHEMA, **EXTRA_SCHEMA}
    errors: list[str] = []
    cal = trading_calendar()
    first, last = cal.index(days[0]), cal.index(days[-1])
    # días previos para la media (con margen por días sin datos del ticker)
    raw = load_symbol(ticker, cal[max(0, first - lookback - 10): last + 1])
    if raw.is_empty():
        return pl.DataFrame(schema=schema), [f"{ticker}: sin datos en los ficheros de 1 minuto"]
    pdc = previous_closes(raw)
    t = pl.col("window_start").dt.time()
    rth = raw.filter((t >= RTH_START) & (t < time(16, 0)))
    sigma, opens, day_idx = sigma_table(rth, lookback)
    rth_by_day = {d: g for (d,), g in rth.partition_by("day", as_dict=True).items()}
    full_by_day = {d: g for (d,), g in raw.partition_by("day", as_dict=True).items()}

    prepared: dict[Date, pl.DataFrame] = {}
    for d in days:
        if d not in opens:
            errors.append(f"{ticker} {d}: sin vela de 09:30")
            continue
        if day_idx[d] < lookback:
            errors.append(f"{ticker} {d}: menos de {lookback} días previos para la banda")
            continue
        p = prepare_day(rth_by_day[d], sigma, d, opens[d], pdc.get(d), close_time, checks)
        if p is None:
            errors.append(f"{ticker} {d}: sin velas suficientes")
            continue
        prepared[d] = p
    if not prepared:
        return pl.DataFrame(schema=schema), errors

    pybroker.disable_progress_bar()
    pybroker.disable_logging()
    pybroker.unregister_columns(sorted(StaticScope.instance().custom_data_cols))
    pybroker.register_columns(SIGNAL_COLUMNS)
    config = StrategyConfig(initial_cash=10_000_000, round_fill_price=False, round_test_result=False,
                            exit_on_last_bar=True, exit_cover_fill_price=PriceType.CLOSE,
                            exit_sell_fill_price=PriceType.CLOSE)
    journal: dict = {}
    strategy = Strategy(to_pybroker_frame(list(prepared.values())),
                        start_date=datetime.combine(min(prepared), time.min),
                        end_date=datetime.combine(max(prepared), time.max), config=config)
    strategy.add_execution(make_exec_fn(entry_mode, exit_mode, journal), [ticker])
    result = strategy.backtest()
    if result is None or result.trades.empty:
        return pl.DataFrame(schema=schema), errors

    contexts: dict[Date, dict] = {}
    rows = []
    for tr in result.trades.reset_index().itertuples(index=False):
        d = pd.Timestamp(tr.entry_date).date()
        if d not in contexts:
            contexts[d] = day_context(full_by_day[d])
        rows.append(_trade_row(tr, journal.get(pd.Timestamp(tr.entry_date), {}), prepared[d],
                               full_by_day[d], pdc.get(d), opens[d], lookback, entry_mode, exit_mode,
                               contexts[d]))
    return check_columns(pl.DataFrame(rows, schema=schema).sort("entry_time")), errors


def _trade_row(tr, t: dict, bars: pl.DataFrame, full_day: pl.DataFrame, previous_day_close: float | None,
               day_open: float, lookback: int, entry_mode: str, exit_mode: str, context: dict) -> dict:
    from strategies.small_caps.engine import make_trade

    naive = bars.with_columns(naive=pl.col("window_start").dt.replace_time_zone(None))
    at = lambda ts: naive.filter(pl.col("naive") == pd.Timestamp(ts).to_pydatetime())
    entry_ts, exit_ts = pd.Timestamp(tr.entry_date), pd.Timestamp(tr.exit_date)
    entry_time = at(entry_ts)["window_start"][0]
    exit_bar = at(exit_ts)
    exit_time = (exit_bar["window_end"][0] if t.get("exit_signal_time") == exit_ts
                 else exit_bar["window_start"][0])
    entry_price, exit_price = float(tr.entry), float(tr.exit)
    side = t.get("side") or tr.type
    long = side == "long"
    held = bars.filter((pl.col("window_start") >= entry_time) & (pl.col("window_start") < exit_time))
    highs = [entry_price, exit_price, *held["high"].to_list()]
    lows = [entry_price, exit_price, *held["low"].to_list()]
    worst, best = (min(lows), max(highs)) if long else (max(highs), min(lows))
    ret = exit_price - entry_price if long else entry_price - exit_price
    stop = t.get("init_stop")
    sig = t.get("signal_time")

    row = make_trade(
        strategy=STRATEGY, ticker=tr.symbol, date=entry_time.date(), side=side,
        previous_day_close=previous_day_close, gap_percentage=None,
        gap_from_prev_day=(entry_price / previous_day_close - 1) * 100 if previous_day_close else None,
        entry_time=entry_time, entry_price=entry_price, stop_loss_price=stop, take_profit_price=None,
        exit_time=exit_time, exit_price=exit_price, exit_reason=t.get("exit_reason") or "eod",
        volume=float(full_day.filter(pl.col("window_start") < entry_time)["volume"].sum()),
        MAE=abs(worst - entry_price) / entry_price * 100, MFE=abs(best - entry_price) / entry_price * 100,
        risk_prct=abs(entry_price - stop) / entry_price * 100 if stop is not None else None,
        target_prct=None, **context,
    )
    row["return"] = float(ret)
    row["ret_prct"] = float(ret / entry_price * 100)
    row.update(
        stop_mode="touch" if exit_mode == "minute" else "check",
        pb_trade_id=int(tr.id), pb_type=tr.type, pb_shares=float(tr.shares), pb_entry=entry_price,
        pb_exit=exit_price, pb_pnl=float(tr.pnl), pb_return_pct=float(tr.return_pct),
        pb_agg_pnl=float(tr.agg_pnl), pb_bars=int(tr.bars), pb_pnl_per_bar=float(tr.pnl_per_bar),
        pb_stop=None, pb_mae=float(tr.mae), pb_mfe=float(tr.mfe),
        lookback_days=lookback,
        sigma_pct=t["sigma"] * 100 if t.get("sigma") is not None else None,
        upper_band=t.get("upper"), lower_band=t.get("lower"), day_open=day_open,
        vwap_at_entry=t.get("vwap_at_entry"),
        signal_time=at(sig)["window_start"][0] if sig is not None else None,
        exit_stop=t.get("exit_stop"), entry_mode=entry_mode, exit_mode=exit_mode,
    )
    return row


def _worker(args):
    import os
    os.environ.setdefault("POLARS_MAX_THREADS", "2")
    ticker, lookback, days, close_time, checks, entry_mode, exit_mode = args
    trades, errors = run_lookback(ticker, lookback, days, close_time, checks, entry_mode, exit_mode)
    return lookback, trades, errors


# --------------------------------------------------------------------------- CLI

def main():
    from strategies.results import results_dir
    from strategies.small_caps.pipeline import print_table, summarize, tradable_days, write
    from strategies.small_caps.pipeline import upsert_summary
    from strategies.small_caps.walk_forward import DEFAULT_PLAN, PHASES, load_plan, periods

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", required=True, help="activo a tradear (p. ej. TQQQ)")
    ap.add_argument("--lookback", type=int, nargs="+", default=[14],
                    help="días previos para el movimiento medio de cada minuto (defecto 14; varios a la vez)")
    ap.add_argument("--entry", choices=ENTRY_MODES, default="touch",
                    help="touch = high/low de la vela del check toca la banda (defecto); close = su close")
    ap.add_argument("--exit", dest="exit_", choices=EXIT_MODES, default="minute",
                    help="minute = cada minuto por toque de banda/VWAP (defecto); check = solo en los "
                         "checks de 30 min con el close")
    ap.add_argument("--first-check", type=parse_hhmm, default=time(10, 0))
    ap.add_argument("--last-check", type=parse_hhmm, default=time(15, 30))
    ap.add_argument("--check-every", type=int, default=30, help="minutos entre checks (defecto 30)")
    ap.add_argument("--close-time", type=parse_hhmm, default=time(15, 59),
                    help="cierre forzado: salida al open de la vela de esta hora (defecto 15:59)")
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--phase", choices=PHASES, default="all")
    ap.add_argument("--windows", nargs="+", metavar="ID")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    ticker = args.ticker.upper()
    if any(lb < 1 for lb in args.lookback):
        ap.error("--lookback debe ser >= 1")
    if not RTH_START < args.first_check <= args.last_check < args.close_time:
        ap.error("se necesita 09:30 < --first-check <= --last-check < --close-time")
    checks = check_times(args.first_check, args.last_check, args.check_every)
    tradable = tradable_days()
    pers = periods(load_plan(args.plan), args.phase, tradable[-1], args.windows)
    days_of = {p: [d for d in tradable if p.start <= d <= p.end] for p in pers}
    all_days = sorted({d for ds in days_of.values() for d in ds})
    if not all_days:
        sys.exit("Los periodos elegidos no tienen días descargados")
    print(f"Noise band py_broker · {ticker} · lookback {', '.join(map(str, args.lookback))} días · "
          f"entrada {args.entry} · salida {args.exit_} · checks {args.first_check:%H:%M}-"
          f"{args.last_check:%H:%M} cada {args.check_every} min · cierre {args.close_time:%H:%M} · "
          f"fase {args.phase.upper()} · {len(pers)} periodos · {len(all_days)} días\n", flush=True)

    t0 = _time.time()
    jobs = [(ticker, lb, all_days, args.close_time, checks, args.entry, args.exit_) for lb in args.lookback]
    results: dict[int, pl.DataFrame] = {}
    errors: list[str] = []
    with ProcessPoolExecutor(max_workers=max(1, min(args.workers, len(jobs))),
                             mp_context=mp.get_context("spawn")) as pool:
        for lb, trades, errs in pool.map(_worker, jobs):
            results[lb] = trades
            errors += errs
            print(f"  lookback {lb:3d}: {len(trades):6d} trades ({_time.time() - t0:.0f}s)", flush=True)

    rows = []
    for lb in args.lookback:
        tag = params_tag(ticker, lb, args.entry, args.exit_)
        out_dir = results_dir(FAMILY) / "backtest" / STRATEGY / tag / TIMEFRAME
        for p in pers:
            t = results[lb].filter(pl.col("date").is_between(p.start, p.end))
            write(t, out_dir / f"{p.name}_py_broker.parquet")
            rows.append({"window": p.window, "phase": p.phase.upper(), "strategy": STRATEGY, "params": tag,
                         "timeframe": TIMEFRAME, "start": p.start, "end": p.end,
                         "trading_days": len(days_of[p]), **summarize(t)})
        print(f"  {tag}: {out_dir}")
    print(f"\nEstadísticas por periodo guardadas en "
          f"{upsert_summary(rows, results_dir(FAMILY) / 'backtest' / 'summary.parquet')}")
    if errors:
        print(f"{len(errors)} días sin operar (primeros 10):")
        for e in errors[:10]:
            print("   ", e)
    print(f"\nResumen ({_time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))


if __name__ == "__main__":
    main()
