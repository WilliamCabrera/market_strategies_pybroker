"""Dónde viven los resultados de cada familia de estrategias.

Cada familia (small_caps, futures, crypto, ...) guarda sus resultados en su propia carpeta:

    strategies/<familia>/results/backtest/<estrategia>/<params>/<tf>/<periodo>[_intrabar]_py_broker.parquet
    strategies/<familia>/results/backtest/summary.parquet
    strategies/<familia>/results/equity/...

Los nombres de estrategia (<estrategia>) son únicos entre familias. La API y `equity_py_broker`
descubren los trades recorriendo todas las familias con las funciones de este módulo.
"""

from __future__ import annotations

from pathlib import Path

STRATEGIES_DIR = Path(__file__).resolve().parent


def results_dir(family: str) -> Path:
    return STRATEGIES_DIR / family / "results"


def families() -> list[str]:
    """Familias con carpeta results/backtest (las que tienen algún backtest)."""
    return sorted(p.parent.parent.name for p in STRATEGIES_DIR.glob("*/results/backtest") if p.is_dir())


def strategy_dirs() -> list[tuple[str, Path]]:
    """[(familia, results/backtest/<estrategia>)] de todas las familias (estrategias py_broker)."""
    out = []
    for fam in families():
        out += [(fam, p) for p in sorted((results_dir(fam) / "backtest").glob("*_py_broker")) if p.is_dir()]
    return out


def find_strategy(name: str) -> tuple[str, Path] | None:
    """(familia, carpeta de backtest) de una estrategia, o None si no tiene resultados."""
    for fam, p in strategy_dirs():
        if p.name == name:
            return fam, p
    return None


def family_of(name: str, default: str = "small_caps") -> str:
    found = find_strategy(name)
    return found[0] if found else default


# etiquetas que algunas estrategias añaden al nombre de sus ficheros de trades, antes de
# _py_broker (p. ej. W01_IS_..._hod_py_broker.parquet): no forman parte del periodo
FILE_TAGS = ("hod_ibs", "hod")  # el más largo primero


def split_trade_name(name: str) -> tuple[str, str]:
    """<periodo>[_intrabar][_<tag>]_py_broker[.parquet] -> (periodo, stops touch|intrabar)."""
    s = name.removesuffix(".parquet").removesuffix("_py_broker")
    for tag in FILE_TAGS:
        s = s.removesuffix(f"_{tag}")
    if s.endswith("_intrabar"):
        return s.removesuffix("_intrabar"), "intrabar"
    return s, "touch"


def trade_files() -> list[dict]:
    """Todos los ficheros de trades del backtest (cada fichero = un periodo de una combinación)."""
    out = []
    for fam, sdir in strategy_dirs():
        for f in sorted(sdir.glob("*/*/*_py_broker.parquet")):
            period, stops = split_trade_name(f.name)
            st = f.stat()
            out.append({"family": fam, "strategy": sdir.name, "params": f.parent.parent.name,
                        "timeframe": f.parent.name, "stops": stops, "period": period,
                        "path": str(f.relative_to(STRATEGIES_DIR.parent)), "size_bytes": st.st_size,
                        "modified": st.st_mtime})
    return out
