"""Construye el dataset de minute aggregates de Massive en Parquet + resamples.

Para cada día de mercado:
  1. descarga us_stocks_sip/minute_aggs_v1/YYYY/MM/YYYY-MM-DD.csv.gz desde S3
  2. lo descomprime y lo convierte a Parquet (timestamps en America/New_York)
  3. genera los resamples pedidos junto al fichero padre, con sufijo del timeframe

Estructura de salida (igual que en S3):
  data/us_stocks_sip/minute_aggs_v1/YYYY/MM/YYYY-MM-DD.parquet          <- 1 minuto
  data/us_stocks_sip/minute_aggs_v1/YYYY/MM/YYYY-MM-DD_15min.parquet    <- resample

Columnas: ticker, window_start (inicio de la barra, NY), open, high, low, close,
          volume, transactions

- Timeframes disponibles: 3min, 5min, 10min, 15min, 30min, 1d (por defecto: 15min).
- Las barras intradía incluyen pre/post-market, igual que el fichero de 1 minuto.
- La barra 1d usa solo la sesión regular (09:30-16:00 NY). Cambiar con --daily-all-hours.
- Si el fichero de 1 minuto ya existe, no se vuelve a descargar: los resamples que falten
  se generan desde él. Con --force se descarga y regenera todo.
- Credenciales leídas de .env (MASSIVE_S3_ACCESS_KEY_ID, MASSIVE_S3_SECRET_KEY).

Uso:
  python build_dataset.py --date 2026-11-19                    # un día, proceso completo
  python build_dataset.py --date 2026-11-18 2026-11-19         # varios días
  python build_dataset.py --date 2026-11-19 --force            # rehacer un día
  python build_dataset.py --start 2026-11-01 --end 2026-11-19  # rango
  python build_dataset.py                                      # últimos 5 años hasta hoy
  python build_dataset.py --timeframes 5min 15min 1d           # elegir timeframes
"""

import os

# Limitar hilos de polars por proceso (debe fijarse antes de importar polars)
os.environ.setdefault("POLARS_MAX_THREADS", "2")

import argparse
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import boto3
import polars as pl
from botocore.config import Config
from botocore.exceptions import ClientError
from dotenv import load_dotenv

BUCKET = "flatfiles"
DATASET = "us_stocks_sip/minute_aggs_v1"
TZ = "America/New_York"
BASE_DIR = Path(__file__).resolve().parent
INTRADAY = {"3min": "3m", "5min": "5m", "10min": "10m", "15min": "15m", "30min": "30m"}
ALL_TIMEFRAMES = [*INTRADAY, "1d"]
DEFAULT_TIMEFRAMES = ["15min"]
COLUMNS = ["ticker", "window_start", "open", "high", "low", "close", "volume", "transactions"]
CSV_SCHEMA = {
    "ticker": pl.Utf8, "volume": pl.Float64, "open": pl.Float64, "close": pl.Float64,
    "high": pl.Float64, "low": pl.Float64, "window_start": pl.Int64, "transactions": pl.Int64,
}

_s3 = None  # un cliente por proceso


def s3_client():
    global _s3
    if _s3 is None:
        load_dotenv(BASE_DIR / ".env")
        key_id = os.getenv("MASSIVE_S3_ACCESS_KEY_ID")
        secret = os.getenv("MASSIVE_S3_SECRET_KEY")
        if not key_id or not secret:
            sys.exit("Faltan MASSIVE_S3_ACCESS_KEY_ID / MASSIVE_S3_SECRET_KEY en .env")
        _s3 = boto3.Session(aws_access_key_id=key_id, aws_secret_access_key=secret).client(
            "s3",
            endpoint_url=os.getenv("MASSIVE_S3_ENDPOINT", "https://files.massive.com"),
            config=Config(signature_version="s3v4", retries={"max_attempts": 5, "mode": "standard"}),
        )
    return _s3


def key_for(d: date) -> str:
    return f"{DATASET}/{d:%Y}/{d:%m}/{d:%Y-%m-%d}.csv.gz"


def list_keys(start: date, end: date) -> list[str]:
    """Lista los ficheros diarios disponibles en S3 entre start y end (inclusive)."""
    s3 = s3_client()
    keys = []
    for year in range(start.year, end.year + 1):
        pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=f"{DATASET}/{year}/")
        for page in pages:
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.endswith(".csv.gz"):
                    continue
                d = date.fromisoformat(key.rsplit("/", 1)[-1].removesuffix(".csv.gz"))
                if start <= d <= end:
                    keys.append(key)
    return sorted(keys)


def out_path(out_root: Path, key: str, suffix: str = "") -> Path:
    rel = key.removeprefix(DATASET + "/").removesuffix(".csv.gz")  # YYYY/MM/YYYY-MM-DD
    return Path(out_root) / DATASET / f"{rel}{suffix}.parquet"


def is_complete(out_root: Path, key: str, timeframes: list[str]) -> bool:
    return out_path(out_root, key).exists() and all(
        out_path(out_root, key, f"_{tf}").exists() for tf in timeframes
    )


def write_parquet(df: pl.DataFrame, path: Path):
    tmp = path.with_suffix(".parquet.tmp")
    df.write_parquet(tmp, compression="zstd", compression_level=3, statistics=True)
    tmp.replace(path)


def aggregate(df: pl.DataFrame, bucket: pl.Expr) -> pl.DataFrame:
    return (
        df.group_by("ticker", bucket.alias("window_start"))
        .agg(
            pl.col("open").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").last(),
            pl.col("volume").sum(),
            pl.col("transactions").sum(),
        )
        .sort("ticker", "window_start")
        .select(COLUMNS)
    )


def resample(df: pl.DataFrame, tf: str, daily_all_hours: bool = False) -> pl.DataFrame:
    if tf == "1d":
        if not daily_all_hours:
            t = pl.col("window_start").dt.time()
            df = df.filter((t >= pl.time(9, 30)) & (t < pl.time(16, 0)))
        return aggregate(df, pl.col("window_start").dt.truncate("1d"))
    return aggregate(df, pl.col("window_start").dt.truncate(INTRADAY[tf]))


def download_minute(key: str, workdir: Path) -> pl.DataFrame:
    gz = workdir / "day.csv.gz"
    for attempt in range(1, 4):  # reintentos ante fallos transitorios (p. ej. ETag no coincide)
        try:
            s3_client().download_file(BUCKET, key, str(gz))
            break
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey") or attempt == 3:
                raise
        except Exception:  # noqa: BLE001
            if attempt == 3:
                raise
        gz.unlink(missing_ok=True)
        time.sleep(5 * attempt)
    df = pl.read_csv(gz, schema_overrides=CSV_SCHEMA)
    return (
        df.with_columns(
            pl.from_epoch("window_start", time_unit="ns")
            .dt.replace_time_zone("UTC")
            .dt.convert_time_zone(TZ)
        )
        .sort("ticker", "window_start")
        .select(COLUMNS)
    )


def process_day(key: str, out_root: str, timeframes: list[str],
                daily_all_hours: bool = False, force: bool = False) -> str:
    out_root = Path(out_root)
    parent = out_path(out_root, key)
    if not force and is_complete(out_root, key, timeframes):
        return "omitido (ya existe)"
    parent.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    if parent.exists() and not force:
        df = pl.read_parquet(parent)  # reutiliza el 1 minuto ya convertido
        source = "desde parquet local"
    else:
        with tempfile.TemporaryDirectory(dir=parent.parent) as tmpdir:
            try:
                df = download_minute(key, Path(tmpdir))
            except ClientError as e:
                if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
                    raise FileNotFoundError(
                        "no existe en S3 (fin de semana, festivo o aún no publicado)") from None
                raise
        source = "descargado"

    done = []
    for tf in timeframes:
        path = out_path(out_root, key, f"_{tf}")
        if force or not path.exists():
            write_parquet(resample(df, tf, daily_all_hours), path)
            done.append(tf)

    # El fichero padre se escribe al final: su existencia + resamples marcan el día completo
    if force or not parent.exists():
        write_parquet(df, parent)
        done.insert(0, "1min")
    return f"OK {len(df):,} filas, {source}, generado: {', '.join(done)} ({time.time() - t0:.1f}s)"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--date", nargs="+", type=date.fromisoformat, metavar="YYYY-MM-DD",
                   help="Uno o varios días concretos (proceso completo)")
    p.add_argument("--years", type=int, default=5, help="Años hacia atrás desde --end (por defecto 5)")
    p.add_argument("--start", type=date.fromisoformat, help="Fecha inicial YYYY-MM-DD (anula --years)")
    p.add_argument("--end", type=date.fromisoformat, default=date.today(), help="Fecha final (por defecto hoy)")
    p.add_argument("--timeframes", nargs="+", choices=ALL_TIMEFRAMES, default=DEFAULT_TIMEFRAMES,
                   help=f"Resamples a generar (por defecto: {' '.join(DEFAULT_TIMEFRAMES)})")
    p.add_argument("--workers", type=int, default=3, help="Días procesados en paralelo (por defecto 3)")
    p.add_argument("--out", type=Path, default=BASE_DIR / "data", help="Carpeta raíz de salida")
    p.add_argument("--force", action="store_true", help="Volver a descargar y regenerar aunque exista")
    p.add_argument("--daily-all-hours", action="store_true", help="La barra 1d incluye pre/post-market")
    args = p.parse_args()

    if args.date:
        keys = sorted({key_for(d) for d in args.date})
        desc = ", ".join(str(d) for d in sorted(set(args.date)))
    else:
        start = args.start or args.end.replace(year=args.end.year - args.years)
        keys = list_keys(start, args.end)
        desc = f"{start} → {args.end}"

    todo = keys if args.force else [k for k in keys if not is_complete(args.out, k, args.timeframes)]
    print(f"{desc}: {len(keys)} día(s), {len(todo)} por procesar | timeframes: 1min + "
          f"{', '.join(args.timeframes)} | workers: {args.workers} -> {args.out / DATASET}", flush=True)
    if not todo:
        print("Nada que hacer.")
        return

    failed = []
    with ProcessPoolExecutor(max_workers=min(args.workers, len(todo))) as pool:
        futures = {
            pool.submit(process_day, k, str(args.out), args.timeframes, args.daily_all_hours, args.force): k
            for k in todo
        }
        for i, fut in enumerate(as_completed(futures), 1):
            key = futures[fut]
            try:
                msg = fut.result()
            except Exception as e:  # noqa: BLE001
                msg = f"ERROR {type(e).__name__}: {e}"
                failed.append(key)
            print(f"[{i}/{len(todo)}] {key.rsplit('/', 1)[-1].removesuffix('.csv.gz')}: {msg}", flush=True)

    if failed:
        print(f"\n{len(failed)} día(s) fallaron (vuelve a ejecutar para reintentarlos):")
        for k in failed:
            print("  ", k)
        sys.exit(1)
    print("\nTodo completado.")


if __name__ == "__main__":
    main()
