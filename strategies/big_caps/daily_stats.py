"""Estadísticas diarias de la sesión regular por ticker, para el universo de big caps.

Cada fichero de 1 minuto se lee UNA vez y se resume en:
    data/derived/big_caps_stats/YYYY/MM/YYYY-MM-DD.parquet
con una fila por ticker:
    rth_open           open de la primera vela de 1 minuto entre 09:30 y 16:00
    rth_close          close de la última vela de 1 minuto antes de 16:00
    rth_high, rth_low
    rth_volume         acciones 09:30-16:00
    rth_dollar_volume  suma de close * volume 09:30-16:00

`load_stats(start, end)` une cada día con el día de TRADING anterior (prev_*). Si un ticker no
cotizó el día anterior, sus prev_* quedan vacíos.

Uso:
    python -m strategies.big_caps.daily_stats              # crea los ficheros que falten
    python -m strategies.big_caps.daily_stats --force
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.daily_stats import trading_calendar
from strategies.small_caps.engine import PROJECT_ROOT, RTH_END, RTH_START, day_file
from strategies.small_caps.progress import Progress

STATS_ROOT = PROJECT_ROOT / "data" / "derived" / "big_caps_stats"
STATS_COLUMNS = ["ticker", "date", "rth_open", "rth_close", "rth_high", "rth_low", "rth_volume",
                 "rth_dollar_volume"]
PREV_COLUMNS = {"rth_open": "prev_open", "rth_close": "prev_close", "rth_high": "prev_high",
                "rth_low": "prev_low", "rth_volume": "prev_volume", "rth_dollar_volume": "prev_dollar_volume"}


def stats_file(d: Date) -> Path:
    return STATS_ROOT / f"{d:%Y}" / f"{d:%m}" / f"{d:%Y-%m-%d}.parquet"


def is_fresh(d: Date) -> bool:
    s = stats_file(d)
    return (s.exists() and s.stat().st_mtime >= day_file(d).stat().st_mtime
            and set(STATS_COLUMNS) <= set(pl.read_parquet_schema(s)))


def compute_day(d: Date) -> int:
    t = pl.col("window_start").dt.time()
    df = (
        pl.scan_parquet(day_file(d))
        .select("ticker", "window_start", "open", "high", "low", "close", "volume")
        .filter((t >= RTH_START) & (t < RTH_END))
        .sort("ticker", "window_start")
        .group_by("ticker")
        .agg(rth_open=pl.col("open").first(), rth_close=pl.col("close").last(),
             rth_high=pl.col("high").max(), rth_low=pl.col("low").min(),
             rth_volume=pl.col("volume").sum(),
             rth_dollar_volume=(pl.col("close") * pl.col("volume")).sum())
        .with_columns(date=pl.lit(d))
        .select(STATS_COLUMNS)
        .sort("ticker")
        .collect()
    )
    out = stats_file(d)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    df.write_parquet(tmp, compression="zstd")
    tmp.replace(out)
    return len(df)


def _compute(d: Date) -> tuple[Date, str | None]:
    try:
        compute_day(d)
        return d, None
    except Exception as e:  # noqa: BLE001
        return d, f"{type(e).__name__}: {e}"


def update(days: list[Date] | None = None, workers: int = 6, force: bool = False, verbose: bool = True) -> None:
    days = trading_calendar() if days is None else days
    todo = [d for d in days if force or not is_fresh(d)]
    if not todo:
        return
    if verbose:
        print(f"[big_caps_stats] calculando {len(todo)} día(s) con {workers} procesos", flush=True)
    os.environ["POLARS_MAX_THREADS"] = "1"
    errors = []
    progress = Progress("big_caps_stats", len(todo), "días", enabled=verbose)
    with ProcessPoolExecutor(max_workers=min(workers, len(todo)), mp_context=mp.get_context("spawn")) as pool:
        for f in as_completed([pool.submit(_compute, d) for d in todo]):
            d, err = f.result()
            if err:
                errors.append(f"{d}: {err}")
            progress.update(**({"errores": len(errors)} if errors else {}))
    if errors:
        raise RuntimeError("big_caps_stats falló en: " + "; ".join(errors[:10]))


def load_stats(start: Date, end: Date, workers: int = 6) -> pl.DataFrame:
    """Estadísticas de [start, end] + las del día de trading anterior (columnas prev_*)."""
    cal = trading_calendar()
    prev_of = {d: p for p, d in zip(cal, cal[1:])}
    days = [d for d in cal if start <= d <= end]
    if not days:
        return pl.DataFrame()
    needed = sorted(set(days) | {prev_of[d] for d in days if d in prev_of})
    update(needed, workers=workers)
    stats = pl.concat([pl.read_parquet(stats_file(d)) for d in needed])
    calendar = pl.DataFrame({"date": list(prev_of), "prev_date": list(prev_of.values())},
                            schema={"date": pl.Date, "prev_date": pl.Date})
    prev = stats.select("ticker", pl.col("date").alias("prev_date"),
                        *[pl.col(k).alias(v) for k, v in PREV_COLUMNS.items()])
    return (stats.filter(pl.col("date").is_between(start, end))
            .join(calendar, on="date", how="left")
            .join(prev, on=["ticker", "prev_date"], how="left"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    update(workers=args.workers, force=args.force)
    print(f"[big_caps_stats] {sum(1 for _ in STATS_ROOT.glob('*/*/*.parquet'))} días en {STATS_ROOT}")


if __name__ == "__main__":
    main()
