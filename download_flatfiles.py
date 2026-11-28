"""Descarga flat files de Massive (minute aggregates de acciones US) desde su endpoint S3.

Las credenciales se leen del fichero .env (nunca hardcoded):
    MASSIVE_S3_ACCESS_KEY_ID, MASSIVE_S3_SECRET_KEY, MASSIVE_S3_ENDPOINT (opcional)

Ejemplos:
    python download_flatfiles.py --date 2026-11-19
    python download_flatfiles.py --start 2026-11-01 --end 2026-11-19
    python download_flatfiles.py --month 2026-11
    python download_flatfiles.py --year 2023 2024 2025 2026
    python download_flatfiles.py --list 2026             # solo lista los ficheros disponibles
"""

import argparse
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from dotenv import load_dotenv

BUCKET = "flatfiles"
DATASET = "us_stocks_sip/minute_aggs_v1"
BASE_DIR = Path(__file__).resolve().parent


def make_client():
    load_dotenv(BASE_DIR / ".env")
    key_id = os.getenv("MASSIVE_S3_ACCESS_KEY_ID")
    secret = os.getenv("MASSIVE_S3_SECRET_KEY")
    if not key_id or not secret:
        sys.exit("Faltan MASSIVE_S3_ACCESS_KEY_ID / MASSIVE_S3_SECRET_KEY en .env")
    session = boto3.Session(aws_access_key_id=key_id, aws_secret_access_key=secret)
    return session.client(
        "s3",
        endpoint_url=os.getenv("MASSIVE_S3_ENDPOINT", "https://files.massive.com"),
        config=Config(signature_version="s3v4"),
    )


def object_key(d: date) -> str:
    return f"{DATASET}/{d:%Y}/{d:%m}/{d:%Y-%m-%d}.csv.gz"


def list_month(s3, period: str) -> list[tuple[str, int]]:
    """Lista ficheros de un mes (YYYY-MM) o de un año completo (YYYY)."""
    prefix = f"{DATASET}/{period.replace('-', '/')}/"
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        keys += [(o["Key"], o["Size"]) for o in page.get("Contents", [])]
    return keys


def download(s3, key: str, out_dir: Path, overwrite: bool = False) -> bool:
    dest = out_dir / key.split("/")[-3] / key.split("/")[-1]  # data/minute_aggs/YYYY/fichero
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not overwrite:
        print(f"  ya existe, se omite: {dest.name}")
        return True
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        s3.download_file(BUCKET, key, str(tmp))
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code")
        if code in ("404", "NoSuchKey"):
            print(f"  no disponible (fin de semana/festivo o aún no publicado): {key}")
        else:
            print(f"  error {code} descargando {key}: {e}")
        tmp.unlink(missing_ok=True)
        return False
    tmp.rename(dest)
    print(f"  OK {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
    return True


def daterange(start: date, end: date):
    d = start
    while d <= end:
        if d.weekday() < 5:  # solo días laborables
            yield d
        d += timedelta(days=1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", type=date.fromisoformat, help="Un día: YYYY-MM-DD")
    g.add_argument("--start", type=date.fromisoformat, help="Inicio del rango: YYYY-MM-DD (usar con --end)")
    g.add_argument("--month", help="Mes completo: YYYY-MM")
    g.add_argument("--year", nargs="+", help="Uno o varios años completos: YYYY [YYYY ...]")
    g.add_argument("--list", metavar="YYYY[-MM]", help="Solo listar ficheros del año o mes")
    p.add_argument("--end", type=date.fromisoformat, help="Fin del rango (por defecto hoy)")
    p.add_argument("--out", type=Path, default=BASE_DIR / "data" / "minute_aggs", help="Carpeta destino")
    p.add_argument("--overwrite", action="store_true", help="Volver a descargar ficheros existentes")
    args = p.parse_args()

    s3 = make_client()

    if args.list:
        files = list_month(s3, args.list)
        for key, size in files:
            print(f"{key}\t{size / 1e6:.1f} MB")
        print(f"Total: {len(files)} ficheros, {sum(s for _, s in files) / 1e9:.2f} GB")
        return

    args.out.mkdir(parents=True, exist_ok=True)

    if args.year:
        keys = [k for y in args.year for k, _ in list_month(s3, y)]
    elif args.month:
        keys = [k for k, _ in list_month(s3, args.month)]
    elif args.date:
        keys = [object_key(args.date)]
    else:
        keys = [object_key(d) for d in daterange(args.start, args.end or date.today())]

    print(f"Descargando {len(keys)} fichero(s) a {args.out}")
    ok = sum(download(s3, k, args.out, args.overwrite) for k in keys)
    print(f"Hecho: {ok}/{len(keys)} descargados")


if __name__ == "__main__":
    main()
