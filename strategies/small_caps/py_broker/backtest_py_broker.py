"""Backtest walk-forward de las estrategias py_broker (mismo plan que `run backtest`).

Las estrategias son intradía y sin estado entre días: cada día se corre UNA vez con pybroker
(un backtest con todos los candidatos del día por combinación) y luego se reparte por periodo.
Los días se reparten entre `workers` procesos.

Resultados:
    results/backtest/<estr>_py_broker/<params>/<tf>/<W01_IS_...>[_intrabar][_<tag>]_py_broker.parquet
    results/backtest/<estr>_py_broker/<params>/<tf>/HOLDOUT[_intrabar][_<tag>]_py_broker.parquet
    (<tag> = file_tag de la spec, p. ej. hod)
    filas en results/backtest/summary.parquet (estrategia = <estr>_py_broker)

Uso (desde la raíz del proyecto):
    python -m strategies.small_caps.py_broker.backtest_py_broker                 # IS + OOS + holdout
    python -m strategies.small_caps.py_broker.backtest_py_broker --phase is --windows W01
    python -m strategies.small_caps.py_broker.backtest_py_broker --stops intrabar --timeframe 15min
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.daily_stats import candidates, load_stats
from strategies.small_caps.pipeline import (DEFAULT_CONFIG, Combo, load_config, print_table,
                                            summarize, tradable_days, upsert_summary, write)
from strategies.small_caps.progress import Progress
from strategies.small_caps.walk_forward import DEFAULT_PLAN, PHASES, load_plan, periods


def _run_one_day(day: Date, runs: list[tuple[str, Combo]], jobs: dict[int, list[dict]], stop_mode: str):
    """Worker: corre todas las (spec, combinación) de un día. Devuelve ({índice: trades}, errores)."""
    from strategies.small_caps.py_broker.engine_py_broker import run_day
    from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES
    out, errors = {}, []
    for i, (name, c) in enumerate(runs):
        if not jobs.get(i):
            continue
        try:
            run = run_day(PY_BROKER_STRATEGIES[name], day, c.timeframe, jobs[i], c.gap, c.risk, c.target,
                          stop_mode, ibs=c.ibs)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name} {c.label} {day}: {type(e).__name__}: {e}")
            continue
        errors += run.errors
        if not run.trades.is_empty():
            out[i] = run.trades
    return out, errors


def file_name(spec, period_name: str, stop_mode: str) -> str:
    from strategies.small_caps.py_broker.engine_py_broker import file_suffix
    return "_".join([period_name] + file_suffix(spec, stop_mode)) + ".parquet"


def main():
    from strategies.small_caps.py_broker.engine_py_broker import STOP_MODES, check_columns, empty_trades
    from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES, pairs

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    ap.add_argument("--phase", choices=PHASES, default="all")
    ap.add_argument("--windows", nargs="+", metavar="ID")
    ap.add_argument("--timeframe")
    ap.add_argument("--strategy", nargs="+", metavar="NOMBRE", choices=sorted(PY_BROKER_STRATEGIES))
    ap.add_argument("--stops", choices=STOP_MODES, default="touch")
    ap.add_argument("--workers", type=int, help="por defecto, [execution].workers del config")
    args = ap.parse_args()

    specs = [PY_BROKER_STRATEGIES[n] for n in (args.strategy or sorted(PY_BROKER_STRATEGIES))]
    cfg, combos = load_config(args.config, args.timeframe, [s.base for s in specs])
    runs = pairs(specs, combos)
    filters = cfg.get("filters", {})
    workers = args.workers or int(cfg.get("execution", {}).get("workers", 6))

    tradable = tradable_days()
    pers = periods(load_plan(args.plan), args.phase, tradable[-1], args.windows)
    days_of = {p: [d for d in tradable if p.start <= d <= p.end] for p in pers}
    empty = [p.name for p, ds in days_of.items() if not ds]
    if empty:
        sys.exit(f"Periodos sin datos descargados: {', '.join(empty)}")
    all_days = sorted({d for ds in days_of.values() for d in ds})
    print(f"Backtest py_broker · fase {args.phase.upper()} · stops={args.stops} · {len(pers)} periodos · "
          f"{len(all_days)} días · {len(runs)} combinaciones · {workers} procesos\n", flush=True)

    t0 = time.time()
    print("Paso 1/3 · estadísticas diarias y previous_day_close", flush=True)
    stats = load_stats(all_days[0], all_days[-1], workers=workers)
    print("Paso 2/3 · candidatos por combinación", flush=True)
    jobs_by_day: dict[Date, dict[int, list[dict]]] = {d: {} for d in all_days}
    for i, (spec, c) in enumerate(runs):
        cands = candidates(stats, spec.prefilter, c.gap, **filters).filter(
            pl.col("date").is_in(all_days))
        for (d,), g in cands.partition_by("date", as_dict=True).items():
            jobs_by_day[d][i] = g.select("ticker", "previous_day_close").to_dicts()
        print(f"  {replace(c, strategy=spec.name).label:60s} {cands.height:6d} candidatos")
    work = [d for d in all_days if jobs_by_day[d]]

    print(f"\nPaso 3/3 · pybroker día a día ({len(work)} días con candidatos)", flush=True)
    os.environ["POLARS_MAX_THREADS"] = "1"
    results: dict[int, list[pl.DataFrame]] = {i: [] for i in range(len(runs))}
    run_names = [(spec.name, c) for spec, c in runs]
    errors: list[str] = []
    n_trades = 0
    progress = Progress("py_broker", len(work), "días")
    with ProcessPoolExecutor(max_workers=min(workers, max(1, len(work))),
                             mp_context=mp.get_context("spawn")) as pool:
        futures = [pool.submit(_run_one_day, d, run_names, jobs_by_day[d], args.stops) for d in work]
        for f in as_completed(futures):
            out, errs = f.result()
            for i, t in out.items():
                results[i].append(t)
                n_trades += len(t)
            errors += errs
            progress.update(trades=f"{n_trades:,}", **({"errores": len(errors)} if errors else {}))

    frames = {i: (pl.concat(ts).sort("date", "ticker", "entry_time") if ts else empty_trades())
              for i, ts in results.items()}
    rows = []
    for p in pers:
        for i, (spec, c) in enumerate(runs):
            pc = replace(c, strategy=spec.name)
            t = frames[i].filter(pl.col("date").is_between(p.start, p.end))
            write(check_columns(t), pc.result_dir("backtest") / file_name(spec, p.name if p.phase != "holdout" else "HOLDOUT",
                                                           args.stops))
            strategy = pc.strategy + ("_intrabar" if args.stops == "intrabar" else "")
            rows.append({"window": p.window, "phase": p.phase.upper(), "strategy": strategy,
                         "params": pc.tag, "timeframe": pc.timeframe, "start": p.start, "end": p.end,
                         "trading_days": len(days_of[p]), **summarize(t)})
    print(f"\nEstadísticas por periodo guardadas en {upsert_summary(rows)}")
    if errors:
        print(f"{len(errors)} errores:")
        for e in errors[:20]:
            print("   ", e)
    print(f"\nResumen ({time.time() - t0:.1f}s):")
    print_table(pl.DataFrame(rows, infer_schema_length=None))


if __name__ == "__main__":
    main()
