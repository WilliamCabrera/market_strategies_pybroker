"""Modo diario (cron) del motor pybroker: pone al día los holdouts de config/daily_py_broker.toml.

Para cada [[job]] mira la fila HOLDOUT del summary de sus combinaciones. Si alguna termina antes
del último día descargado (o no existe), relanza el script con `--phase holdout`, que recalcula
el holdout entero y reescribe HOLDOUT_py_broker.parquet + su fila del summary. Si todo está al
día no corre nada, así el cron puede lanzarlo cada hora.

Uso (desde la raíz del proyecto):
    python -m strategies.holdout_update_py_broker            # solo lo que esté atrasado
    python -m strategies.holdout_update_py_broker --dry-run  # dice qué correría, sin correr
    python -m strategies.holdout_update_py_broker --force    # relanza todos los jobs
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.results import results_dir
from strategies.small_caps.pipeline import DEFAULT_CONFIG, load_config, tradable_days

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_JOBS = ROOT / "config" / "daily_py_broker.toml"


def holdout_rows(family: str) -> pl.DataFrame:
    path = results_dir(family) / "backtest" / "summary.parquet"
    if not path.exists():
        return pl.DataFrame(schema={"strategy": pl.Utf8, "params": pl.Utf8, "timeframe": pl.Utf8, "end": pl.Date})
    return (pl.read_parquet(path).filter(pl.col("phase") == "HOLDOUT")
            .select("strategy", "params", "timeframe", pl.col("end").cast(pl.Date)))


def holdout_end(job: dict) -> tuple[Date | None, str]:
    """Último día del holdout más atrasado del job (None = falta alguno) y descripción."""
    if job["check"] == "small_caps":
        from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES, pairs
        specs = [PY_BROKER_STRATEGIES[n] for n in job["strategies"]]
        _, combos = load_config(DEFAULT_CONFIG, None, [s.base for s in specs])
        want = {(s.name, c.tag, c.timeframe) for s, c in pairs(specs, combos)}
        rows = holdout_rows("small_caps")
        ends = {(r["strategy"], r["params"], r["timeframe"]): r["end"] for r in rows.iter_rows(named=True)}
        found = [ends.get(k) for k in want]
        n = len(want)
    elif job["check"] == "futures":
        rows = holdout_rows("futures").filter((pl.col("strategy") == job["strategy"])
                                              & pl.col("params").str.starts_with(job["params_prefix"]))
        found = rows["end"].to_list() or [None]
        n = rows.height
    else:
        sys.exit(f"{job['name']}: check desconocido {job['check']!r}")
    end = None if any(e is None for e in found) else min(found)
    return end, f"{n} holdouts"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=Path, default=DEFAULT_JOBS)
    ap.add_argument("--dry-run", action="store_true", help="solo dice qué está atrasado")
    ap.add_argument("--force", action="store_true", help="relanza todos los jobs aunque estén al día")
    args = ap.parse_args()

    jobs = tomllib.loads(args.jobs.read_text())["job"]
    last = tradable_days()[-1]
    print(f"Holdouts pybroker · último día descargado {last}")
    stale = []
    for job in jobs:
        end, desc = holdout_end(job)
        late = args.force or end is None or end < last
        state = "sin holdout" if end is None else f"hasta {end}"
        print(f"  {job['name']:18s} {desc:12s} {state:18s} {'→ actualizar' if late else 'al día'}")
        if late:
            stale.append(job)
    if not stale:
        print("\nNada que hacer.")
        return
    if args.dry_run:
        return

    failed = []
    for job in stale:
        cmd = [sys.executable, "-m", job["module"], *job["args"], "--phase", "holdout"]
        print(f"\n=== {job['name']}: {' '.join(cmd[1:])}", flush=True)
        if subprocess.run(cmd, cwd=ROOT).returncode != 0:
            failed.append(job["name"])
    if failed:
        sys.exit(f"\nFallaron: {', '.join(failed)}")
    print("\nHoldouts pybroker al día.")


if __name__ == "__main__":
    main()
