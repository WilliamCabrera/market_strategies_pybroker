"""Tabla de estadísticas diarias por ticker, con el cierre previo ya resuelto.

Cada fichero de 1 minuto se lee UNA vez y se resume en un fichero pequeño:
    data/derived/daily_stats/YYYY/MM/YYYY-MM-DD.parquet
con una fila por ticker:
    rth_close         último close con hora < 16:00 (será el previous_day_close del día siguiente)
    premarket_close   último close con hora < 09:30
    max_rth_close     close máximo entre 09:30 y 16:00
    max_close         close máximo del día con premarket (04:00-16:00)
    day_high, day_low high máximo / low mínimo del día con premarket (04:00-16:00)
    premarket_volume, rth_volume

`load_stats(start, end)` une cada día con el día de TRADING anterior (el fichero descargado
anterior, así que fines de semana y festivos no cuentan) y añade `previous_day_close`. Si un
ticker no cotizó el día anterior, su previous_day_close queda vacío (no se usa uno más antiguo).

Los pre-filtros (find_gappers / find_spikers) se convierten en un filtro sobre esta tabla:
    gap % = (precio del día / previous_day_close - 1) * 100

Uso:
    python -m strategies.small_caps.daily_stats              # crea los ficheros que falten
    python -m strategies.small_caps.daily_stats --workers 6 --force
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.progress import Progress
from strategies.small_caps.engine import (DATA_ROOT, PROJECT_ROOT, RTH_END, RTH_START, day_file,
                                          find_gappers, find_range_spikers, find_spikers)

STATS_ROOT = PROJECT_ROOT / "data" / "derived" / "daily_stats"

# columna de precio que usa cada pre-filtro para medir el gap
PREFILTER_PRICE = {
    find_gappers: "premarket_close",   # ¿quién llega a la apertura con gap >= X%?
    find_spikers: "max_close",         # ¿quién cerró alguna vela del día (con premarket) >= X%?
    find_range_spikers: "max_close",   # (solo filtro de precio; el % es el rango del día)
}
# pre-filtros cuyo % no es un gap sobre previous_day_close
PREFILTER_PCT = {
    find_range_spikers: (pl.col("day_high") / pl.col("day_low") - 1) * 100,  # rango del día
}
# columnas que debe tener un fichero de estadísticas; si le falta alguna, se recalcula
STATS_COLUMNS = ["ticker", "date", "rth_close", "premarket_close", "max_rth_close", "max_close",
                 "day_high", "day_low", "premarket_volume", "rth_volume"]


def stats_file(d: Date) -> Path:
    return STATS_ROOT / f"{d:%Y}" / f"{d:%m}" / f"{d:%Y-%m-%d}.parquet"


def trading_calendar() -> list[Date]:
    """Días con fichero de 1 minuto descargado, ordenados."""
    return sorted(Date.fromisoformat(f.stem) for f in DATA_ROOT.glob("*/*/*.parquet") if "_" not in f.stem)


def is_fresh(d: Date) -> bool:
    s = stats_file(d)
    return (s.exists() and s.stat().st_mtime >= day_file(d).stat().st_mtime
            and set(STATS_COLUMNS) <= set(pl.read_parquet_schema(s)))


def compute_day(d: Date) -> int:
    """Resume el fichero de 1 minuto de un día. Devuelve el número de tickers."""
    t = pl.col("window_start").dt.time()
    pre = t < RTH_START
    rth = (t >= RTH_START) & (t < RTH_END)
    df = (
        pl.scan_parquet(day_file(d))
        .select("ticker", "window_start", "high", "low", "close", "volume")
        .sort("ticker", "window_start")
        .group_by("ticker")
        .agg(
            rth_close=pl.col("close").filter(t < RTH_END).last(),
            premarket_close=pl.col("close").filter(pre).last(),
            max_rth_close=pl.col("close").filter(rth).max(),
            max_close=pl.col("close").filter(t < RTH_END).max(),
            day_high=pl.col("high").filter(t < RTH_END).max(),
            day_low=pl.col("low").filter(t < RTH_END).min(),
            premarket_volume=pl.col("volume").filter(pre).sum(),
            rth_volume=pl.col("volume").filter(rth).sum(),
        )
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


def _compute(d: Date) -> tuple[Date, int | None, str | None]:
    try:
        return d, compute_day(d), None
    except Exception as e:  # noqa: BLE001
        return d, None, f"{type(e).__name__}: {e}"


def update(days: list[Date] | None = None, workers: int = 6, force: bool = False,
           verbose: bool = True) -> None:
    """Crea (en paralelo, un día por tarea) los ficheros de estadísticas que falten o estén
    desactualizados respecto a su fichero de 1 minuto."""
    days = trading_calendar() if days is None else days
    todo = [d for d in days if force or not is_fresh(d)]
    if not todo:
        return
    if verbose:
        print(f"[daily_stats] calculando {len(todo)} día(s) con {workers} procesos", flush=True)
    os.environ["POLARS_MAX_THREADS"] = "1"
    errors = []
    progress = Progress("daily_stats", len(todo), "días", enabled=verbose)
    with ProcessPoolExecutor(max_workers=min(workers, len(todo)), mp_context=mp.get_context("spawn")) as pool:
        futures = [pool.submit(_compute, d) for d in todo]
        for f in as_completed(futures):
            d, n, err = f.result()
            if err:
                errors.append(f"{d}: {err}")
            progress.update(**({"errores": len(errors)} if errors else {}))
    if errors:
        raise RuntimeError("daily_stats falló en: " + "; ".join(errors[:10]))


def load_stats(start: Date, end: Date, workers: int = 6) -> pl.DataFrame:
    """Estadísticas de [start, end] con previous_day_close del día de trading anterior.
    Calcula antes los ficheros de estadísticas que falten (incluido el día previo a start)."""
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
    prev_close = stats.select("ticker", pl.col("date").alias("prev_date"),
                              pl.col("rth_close").alias("previous_day_close"))
    return (
        stats.filter(pl.col("date").is_between(start, end))
        .join(calendar, on="date", how="left")
        .join(prev_close, on=["ticker", "prev_date"], how="left")
    )


def candidates(stats: pl.DataFrame, prefilter, gap: float, min_price: float = 1.0,
               max_price: float = 20.0) -> pl.DataFrame:
    """Equivalente a `prefilter(date, gap, ...)` para todos los días de `stats` a la vez.
    Devuelve ticker, date, previous_day_close, gap_percentage (gap real del pre-filtro)."""
    price = pl.col(PREFILTER_PRICE[prefilter])
    pct = PREFILTER_PCT.get(prefilter, (price / pl.col("previous_day_close") - 1) * 100)
    return (
        stats.filter((pl.col("previous_day_close") > 0)
                     & ((pl.col("day_low") > 0) if prefilter in PREFILTER_PCT else pl.lit(True)))
        .with_columns(gap_percentage=pct)
        .filter((pl.col("gap_percentage") >= gap) & price.is_between(min_price, max_price))
        .select("ticker", "date", "previous_day_close", "gap_percentage")
        .sort("date", "ticker")
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true", help="recalcula todos los días")
    args = ap.parse_args()
    update(workers=args.workers, force=args.force)
    n = sum(1 for _ in STATS_ROOT.glob("*/*/*.parquet"))
    print(f"[daily_stats] {n} días en {STATS_ROOT}")


if __name__ == "__main__":
    main()
