"""Corre las estrategias py_broker un día concreto (todos los candidatos o un solo ticker).

Los parámetros (gap, risk, target) y el timeframe salen del [[run]] de la estrategia base en
config/small_caps_strategies.toml: vertical_spike_py_broker usa los de vertical_spike, etc.

  Todos los candidatos del día (un backtest de pybroker con todos los tickers a la vez):
      results/day/<estr>_py_broker/<params>/<tf>/<fecha>[_intrabar]_py_broker.parquet
  Un ticker:
      results/day/<estr>_py_broker/<params>/<tf>/<fecha>_<TICKER>[_intrabar]_py_broker.parquet
      --plot: además, gráfico con los trades (mismo nombre, .html) y lo abre en el navegador

Uso (desde la raíz del proyecto):
    python -m strategies.small_caps.py_broker.run_py_broker --date 2026-11-19
    python -m strategies.small_caps.py_broker.run_py_broker --date 2026-11-19 --timeframe 1min
    python -m strategies.small_caps.py_broker.run_py_broker --date 2026-11-19 --ticker ABCD --plot
    python -m strategies.small_caps.py_broker.run_py_broker --strategy vertical_spike_py_broker \\
        --date 2026-11-19 --ticker ABCD --timeframe 15min --stops intrabar --plot
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.daily_stats import candidates, load_stats
from strategies.small_caps.engine import load_tickers
from strategies.small_caps.pipeline import (DEFAULT_CONFIG, load_config, print_table, summarize,
                                            tradable_days, write)
from strategies.small_caps.py_broker.engine_py_broker import (STOP_MODES, check_columns, file_suffix, prepare_bars,
                                                            run_day)
from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES, pairs

TRADE_COLUMNS = ["ticker", "entry_time", "entry_price", "stop_loss_price", "take_profit_price",
                 "exit_time", "exit_price", "exit_reason", "MAE", "MFE", "ret_prct"]


def output_name(spec, day: Date, ticker: str | None, stop_mode: str, ext: str) -> str:
    return "_".join([str(day)] + ([ticker] if ticker else []) + file_suffix(spec, stop_mode)) + ext


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--date", type=Date.fromisoformat, help="por defecto, el último día descargado")
    ap.add_argument("--ticker", help="solo este ticker (por defecto, todos los candidatos del día)")
    ap.add_argument("--timeframe", help="1min, 15min, ... (por defecto, el del config)")
    ap.add_argument("--strategy", nargs="+", metavar="NOMBRE", choices=sorted(PY_BROKER_STRATEGIES),
                    help=f"por defecto, todas: {', '.join(sorted(PY_BROKER_STRATEGIES))}")
    ap.add_argument("--stops", choices=STOP_MODES, default="touch",
                    help="touch = stop/target por toque de high/low, salida al open siguiente, "
                         "como el motor propio (defecto); intrabar = stops nativos de pybroker, "
                         "salida al precio del stop en la misma vela")
    ap.add_argument("--plot", action="store_true",
                    help="gráfico con los trades del ticker (solo con --ticker)")
    ap.add_argument("--no-open", action="store_true", help="con --plot: guarda el HTML sin abrirlo")
    args = ap.parse_args()

    if args.plot and not args.ticker:
        ap.error("--plot solo se puede usar con --ticker (un ticker, un día, un timeframe)")
    ticker = args.ticker.upper() if args.ticker else None
    specs = [PY_BROKER_STRATEGIES[n] for n in (args.strategy or sorted(PY_BROKER_STRATEGIES))]
    cfg, combos = load_config(args.config, args.timeframe, [s.base for s in specs])

    tradable = tradable_days()
    day = args.date or tradable[-1]
    if day not in tradable:
        sys.exit(f"{day}: no hay datos de ese día (o de su día previo)")

    t0 = time.time()
    filters = cfg.get("filters", {})
    stats = load_stats(day, day, workers=int(cfg.get("execution", {}).get("workers", 6)))
    print(f"py_broker · {day}" + (f" · {ticker}" if ticker else " · todos los candidatos")
          + f" · stops={args.stops} · {len(pairs(specs, combos))} combinaciones\n")

    rows, errors = [], []
    for spec, c in pairs(specs, combos):
        pb_combo = replace(c, strategy=spec.name)
        cands = candidates(stats, spec.prefilter, c.gap, **filters)
        if ticker:
            cands = cands.filter(pl.col("ticker") == ticker)
        jobs = cands.select("ticker", "previous_day_close").to_dicts()

        run = run_day(spec, day, c.timeframe, jobs, c.gap, c.risk, c.target, args.stops, ibs=c.ibs)
        errors += run.errors
        out_dir = pb_combo.result_dir("day")
        path = write(check_columns(run.trades), out_dir / output_name(spec, day, ticker, args.stops, ".parquet"))

        print(f"== {pb_combo.label}: {len(jobs)} candidatos, {len(run.trades)} trades → {path}")
        if ticker and not jobs:
            print(f"   {ticker} no pasa el pre-filtro de {spec.base} ese día "
                  f"(gap >= {c.gap:g}% y precio {filters.get('min_price', 1)}-{filters.get('max_price', 20)}): "
                  "sin trades")
        if not run.trades.is_empty():
            print_table(run.trades.select(TRADE_COLUMNS))

        if args.plot:
            bars = run.bars.get(ticker)
            pdc = jobs[0]["previous_day_close"] if jobs else None
            if bars is None:  # no es candidato: velas del día sin señales, para verlo igual
                data = load_tickers(day, [ticker], c.timeframe)
                stat = stats.filter(pl.col("ticker") == ticker)
                pdc = stat["previous_day_close"][0] if not stat.is_empty() else None
                if ticker in data:
                    bars = prepare_bars(data[ticker], pdc or 0.0, c.gap, spec, c.ibs)
            if bars is None:
                print(f"   {ticker}: sin datos en {day} ({c.timeframe}); no hay gráfico")
            else:
                gap_price = pdc * (1 + c.gap / 100) if pdc and spec.signal == "gap" else None
                html = plot_trades_for(spec, pb_combo, day, ticker, args.stops, bars, run.trades,
                                       gap_price, out_dir, not args.no_open)
                print(f"   gráfico: {html}")
        print()
        rows.append({"strategy": pb_combo.strategy, "params": pb_combo.tag, "timeframe": c.timeframe,
                     **summarize(run.trades)})

    if errors:
        print(f"{len(errors)} errores:")
        for e in errors[:20]:
            print("   ", e)
    print(f"Resumen ({time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))


def plot_trades_for(spec, pb_combo, day, ticker, stop_mode, bars, trades, gap_price, out_dir, open_browser):
    from strategies.small_caps.plot_trades import plot_trades  # plotly solo si hace falta
    title = (f"{ticker} · {day} · {pb_combo.timeframe} · {spec.name} {pb_combo.tag} · stops={stop_mode}"
             f" · {len(trades)} trade(s)")
    return plot_trades(bars, trades.filter(pl.col("ticker") == ticker), title,
                       out_dir / output_name(spec, day, ticker, stop_mode, ".html"),
                       gap_price=gap_price, open_browser=open_browser)


if __name__ == "__main__":
    main()
