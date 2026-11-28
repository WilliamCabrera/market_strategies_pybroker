"""Config y utilidades comunes de las estrategias de small caps (todas corren con pybroker).

  - load_config / Combo: combinaciones (estrategia, parámetros, timeframe) del config
  - tradable_days, summarize, write, print_table, upsert_summary (results/backtest/summary.parquet)

Los ficheros de datos nunca se modifican: los periodos (día, rango, ventanas IS/OOS) solo
deciden QUÉ días se leen.
"""

from __future__ import annotations

import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.daily_stats import trading_calendar
from strategies.small_caps.engine import PROJECT_ROOT, TIMEFRAMES

DEFAULT_CONFIG = PROJECT_ROOT / "config" / "small_caps_strategies.toml"
RESULTS_DIR = Path(__file__).resolve().parent / "results"
SUMMARY_KEYS = ["window", "phase", "strategy", "params", "timeframe"]


@dataclass(frozen=True)
class Combo:
    """Una ejecución del config: estrategia + parámetros + timeframe."""
    strategy: str
    gap: float
    risk: float
    target: float | None   # None = sin take profit (salida por cierre forzado)
    timeframe: str
    ibs: float | None = None   # señal además con IBS de la vela < ibs

    @property
    def tag(self) -> str:
        fmt = lambda x: f"{x:g}"
        tag = f"gap{fmt(self.gap)}_risk{fmt(self.risk)}_tp{'eod' if self.target is None else fmt(self.target)}"
        return tag + (f"_ibs{fmt(self.ibs)}" if self.ibs is not None else "")

    def result_dir(self, mode: str) -> Path:
        """results/<modo>/<estrategia>/<params>/<timeframe>/"""
        return RESULTS_DIR / mode / self.strategy / self.tag / self.timeframe

    @property
    def label(self) -> str:
        return f"{self.strategy} {self.tag} [{self.timeframe}]"


def target_of(p: dict) -> float | None:
    t = p.get("target")
    return None if t is None or str(t).lower() in ("eod", "none", "null") else float(t)


def load_config(path: Path, timeframe: str | None = None,
                strategies: list[str] | None = None) -> tuple[dict, list[Combo]]:
    """Lee y valida el config.
    timeframe (CLI): sustituye al de cada [[run]].
    strategies (CLI): solo esas bases del config (con sus params del config). Cada [[run]] es
    la base de una o más specs de py_broker/registry_py_broker.py."""
    from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES
    known = {s.base for s in PY_BROKER_STRATEGIES.values()}
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    runs = cfg.get("run", [])
    if not runs:
        sys.exit(f"{path}: no hay ningún [[run]] definido")
    default_tf = cfg.get("execution", {}).get("timeframe", "1min")
    if timeframe and timeframe not in TIMEFRAMES:
        sys.exit(f"timeframe '{timeframe}' no soportado. Disponibles: {', '.join(TIMEFRAMES)}")
    if strategies:
        unknown = set(strategies) - known
        if unknown:
            sys.exit(f"Estrategia desconocida: {', '.join(sorted(unknown))}. Disponibles: {', '.join(sorted(known))}")
        missing = set(strategies) - {r.get("strategy") for r in runs}
        if missing:
            sys.exit(f"{path}: no hay [[run]] con params para: {', '.join(sorted(missing))}")
        runs = [r for r in runs if r.get("strategy") in strategies]
    combos = []
    for r in runs:
        name = r.get("strategy")
        if name not in known:
            sys.exit(f"{path}: estrategia desconocida '{name}'. Disponibles: {', '.join(sorted(known))}")
        tf = timeframe or r.get("timeframe", default_tf)
        if tf not in TIMEFRAMES:
            sys.exit(f"{path}: {name}: timeframe '{tf}' no soportado. Disponibles: {', '.join(TIMEFRAMES)}")
        for p in r.get("params", []):
            missing = {"gap", "risk"} - set(p)
            if missing:
                sys.exit(f"{path}: {name} {p}: faltan {sorted(missing)}")
            ibs = float(p["ibs"]) if "ibs" in p else None
            if ibs is not None and not 0 < ibs <= 1:
                sys.exit(f"{path}: {name} {p}: ibs debe estar entre 0 y 1")
            combos.append(Combo(name, float(p["gap"]), float(p["risk"]), target_of(p), tf, ibs))
    return cfg, combos


def tradable_days() -> list[Date]:
    """Días descargados que tienen día previo (el primero no tiene previous_day_close)."""
    cal = trading_calendar()
    if not cal:
        sys.exit("No hay datos descargados")
    return cal[1:]


def summarize(trades: pl.DataFrame) -> dict:
    """Estadísticas de un conjunto de trades (de un periodo)."""
    if trades.is_empty():
        return {"trades": 0, "days_with_trades": 0, "win_rate": None, "avg_ret_prct": None,
                "median_ret_prct": None, "sum_ret_prct": None, "profit_factor": None,
                "max_MAE": None}
    r = trades["ret_prct"]
    loss = -r.filter(r < 0).sum()
    return {
        "trades": len(trades),
        "days_with_trades": trades["date"].n_unique(),
        "win_rate": float((r > 0).mean() * 100),
        "avg_ret_prct": float(r.mean()),
        "median_ret_prct": float(r.median()),
        "sum_ret_prct": float(r.sum()),
        "profit_factor": float(r.filter(r > 0).sum() / loss) if loss > 0 else None,
        "max_MAE": float(trades["MAE"].max()),
    }


def write(df: pl.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(path)
    return path


def print_table(df: pl.DataFrame) -> None:
    with pl.Config(tbl_rows=200, tbl_cols=30, tbl_width_chars=250, float_precision=2,
                   tbl_hide_dataframe_shape=True, tbl_hide_column_data_types=True):
        print(df)


def upsert_summary(rows: list[dict], path: Path | None = None) -> Path:
    """summary.parquet acumula: se reemplazan las filas de los mismos (ventana, fase, estrategia,
    params, timeframe) y se conservan las demás (p. ej. correr IS y luego OOS deja ambas).
    path: por defecto el de small caps (results/backtest/summary.parquet)."""
    new = pl.DataFrame(rows, infer_schema_length=None)
    path = path or RESULTS_DIR / "backtest" / "summary.parquet"
    if path.exists():
        old = pl.read_parquet(path)
        new = pl.concat([old.join(new.select(SUMMARY_KEYS), on=SUMMARY_KEYS, how="anti"), new],
                        how="diagonal_relaxed")
    return write(new.sort("strategy", "params", "timeframe", "window", "phase"), path)
