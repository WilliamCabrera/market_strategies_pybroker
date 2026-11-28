"""Utilidades comunes de las estrategias intradía de small caps (la simulación la hace pybroker,
ver py_broker/engine_py_broker.py).

- Carga de datos de 1 minuto (o de otro timeframe) para un grupo de tickers de un día.
- Pre-filtros de candidatos (find_gappers / find_spikers / find_range_spikers).
- Esquema común de los trades (TRADE_SCHEMA), contexto del día, stop y target.

Convenciones:
- Porcentajes como números: 35 = 35 %.
- Horas en America/New_York. Sesión regular 09:30-16:00.
- Sin lookahead: las decisiones se toman al CIERRE de una vela y se ejecutan al OPEN de la
  vela siguiente (entradas y salidas).
"""

from __future__ import annotations

from datetime import date as Date, time, timedelta
from pathlib import Path

import polars as pl

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = PROJECT_ROOT / "data" / "us_stocks_sip" / "minute_aggs_v1"
TZ = "America/New_York"
RTH_START = time(9, 30)
RTH_END = time(16, 0)
# timeframes disponibles en disco (1min + resamples) y su duración en minutos
TIMEFRAMES = {"1min": 1, "3min": 3, "5min": 5, "10min": 10, "15min": 15, "30min": 30}

TRADE_SCHEMA = {
    "strategy": pl.Utf8,
    "ticker": pl.Utf8,
    "date": pl.Date,
    "side": pl.Utf8,
    "previous_day_close": pl.Float64,
    "gap_percentage": pl.Float64,         # gap recibido como parámetro (%)
    "gap_from_prev_day": pl.Float64,      # gap real: open 09:30 vs cierre previo (%)
    "entry_time": pl.Datetime("ns", TZ),
    "entry_price": pl.Float64,
    "stop_loss_price": pl.Float64,
    "take_profit_price": pl.Float64,      # null = salida EOD
    "exit_time": pl.Datetime("ns", TZ),
    "exit_price": pl.Float64,
    "exit_reason": pl.Utf8,               # stop_loss | take_profit | eod
    "volume": pl.Float64,                 # volumen acumulado desde 04:00 hasta la entrada
    # contexto del día (lo añade el runner a todos los trades; ver day_context). Son valores del
    # día COMPLETO, solo para análisis: las estrategias no deben usarlos para decidir (lookahead)
    "premarket_high": pl.Float64,         # máximo high 04:00-09:30
    "premarket_high_time": pl.Datetime("ns", TZ),
    "premarket_low": pl.Float64,          # mínimo low 04:00-09:30
    "hod": pl.Float64,                    # high of day: máximo high de la sesión 09:30-16:00
    "hod_time": pl.Datetime("ns", TZ),
    "lod": pl.Float64,                    # low of day: mínimo low de la sesión 09:30-16:00
    "MAE": pl.Float64,                    # máxima excursión adversa (% sobre entrada, >= 0)
    "MFE": pl.Float64,                    # máxima excursión favorable (% sobre entrada, >= 0)
    "return": pl.Float64,                 # P&L por acción ($)
    "ret_prct": pl.Float64,               # P&L en % sobre la entrada
    "risk_prct": pl.Float64,
    "target_prct": pl.Float64,
}


# --------------------------------------------------------------------------- datos

def day_file(date: str | Date, timeframe: str = "1min") -> Path:
    d = Date.fromisoformat(str(date))
    suffix = "" if timeframe == "1min" else f"_{timeframe}"
    return DATA_ROOT / f"{d:%Y}" / f"{d:%m}" / f"{d:%Y-%m-%d}{suffix}.parquet"


def load_tickers(date: str | Date, tickers: list[str], timeframe: str = "1min") -> dict[str, pl.DataFrame]:
    """Carga en memoria los datos de varios tickers de un día. Devuelve {ticker: DataFrame}.

    Añade la columna `window_end` (= window_start + duración de la vela): el close de una vela
    se conoce en window_end, así que las decisiones tomadas con ese close se ejecutan a partir
    de window_end (open de la vela siguiente)."""
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe '{timeframe}' no soportado. Disponibles: {', '.join(TIMEFRAMES)}")
    path = day_file(date, timeframe)
    if not path.exists():
        hint = "make day DATE=" + str(date) + ("" if timeframe == "1min" else f" TIMEFRAMES={timeframe}")
        raise FileNotFoundError(f"No existe {path}. Genéralo con: {hint}")
    df = (
        pl.scan_parquet(path)
        .filter(pl.col("ticker").is_in(list(set(tickers))))
        .with_columns(window_end=pl.col("window_start") + pl.duration(minutes=TIMEFRAMES[timeframe]))
        .collect()
        .sort("ticker", "window_start")
    )
    return {t: g for (t,), g in df.partition_by("ticker", as_dict=True).items()}


def load_ticker(date: str | Date, ticker: str, timeframe: str = "1min") -> pl.DataFrame:
    return load_tickers(date, [ticker], timeframe).get(ticker, pl.DataFrame())


def previous_trading_day(date: str | Date) -> Date | None:
    """Día de mercado anterior con fichero descargado."""
    d = Date.fromisoformat(str(date))
    for i in range(1, 15):
        prev = d - timedelta(days=i)
        if day_file(prev).exists():
            return prev
    return None


def find_gappers(date: str | Date, min_gap_pct: float = 30, min_price: float = 1.0,
                 max_price: float = 20.0) -> pl.DataFrame:
    """Utilidad para generar jobs: tickers con gap >= min_gap_pct, medido con el cierre de la
    última vela premarket (antes de 09:30) vs el cierre 16:00 previo. Sin lookahead.

    Devuelve columnas: ticker, date, previous_day_close, gap_percentage.
    """
    d = Date.fromisoformat(str(date))
    prev = previous_trading_day(d)
    if prev is None:
        raise FileNotFoundError(f"No hay día previo descargado para {d}")

    t = pl.col("window_start").dt.time()
    prev_close = (
        pl.scan_parquet(day_file(prev)).filter(t < RTH_END)
        .group_by("ticker").agg(pl.col("close").sort_by("window_start").last().alias("previous_day_close"))
    )
    day_open = (
        pl.scan_parquet(day_file(d)).filter(t < RTH_START)
        .group_by("ticker").agg(pl.col("close").sort_by("window_start").last().alias("open"))
    )
    return (
        day_open.join(prev_close, on="ticker")
        .with_columns(gap_percentage=(pl.col("open") / pl.col("previous_day_close") - 1) * 100)
        .filter(
            (pl.col("gap_percentage") >= min_gap_pct)
            & pl.col("open").is_between(min_price, max_price)
        )
        .select("ticker", pl.lit(d).alias("date"), "previous_day_close", "gap_percentage")
        .sort("gap_percentage", descending=True)
        .collect()
    )


def find_spikers(date: str | Date, min_gap_pct: float = 30, min_price: float = 1.0,
                 max_price: float = 20.0) -> pl.DataFrame:
    """Pre-filtro de jobs para estrategias intradía: tickers con alguna vela del día
    (premarket incluido, 04:00-16:00) cerrando >= min_gap_pct sobre el cierre previo.

    Solo descarta tickers que nunca podrían dar señal; la estrategia aplica su propia regla
    vela a vela, así que el resultado es el mismo que correr sobre todos los tickers.
    Devuelve columnas: ticker, date, previous_day_close, gap_percentage (máximo gap del día).
    """
    d = Date.fromisoformat(str(date))
    prev = previous_trading_day(d)
    if prev is None:
        raise FileNotFoundError(f"No hay día previo descargado para {d}")

    t = pl.col("window_start").dt.time()
    prev_close = (
        pl.scan_parquet(day_file(prev)).filter(t < RTH_END)
        .group_by("ticker").agg(pl.col("close").sort_by("window_start").last().alias("previous_day_close"))
    )
    day_max = (
        pl.scan_parquet(day_file(d)).filter(t < RTH_END)
        .group_by("ticker").agg(pl.col("close").max().alias("max_close"))
    )
    return (
        day_max.join(prev_close, on="ticker")
        .with_columns(gap_percentage=(pl.col("max_close") / pl.col("previous_day_close") - 1) * 100)
        .filter(
            (pl.col("gap_percentage") >= min_gap_pct)
            & pl.col("max_close").is_between(min_price, max_price)
        )
        .select("ticker", pl.lit(d).alias("date"), "previous_day_close", "gap_percentage")
        .sort("gap_percentage", descending=True)
        .collect()
    )


def find_range_spikers(date: str | Date, min_range_pct: float = 500, min_price: float = 1.0,
                       max_price: float = 20.0) -> pl.DataFrame:
    """Pre-filtro para señales de rango de UNA vela (high / low - 1 >= X %): tickers cuyo
    rango del día (04:00-16:00, high máximo / low mínimo) es >= min_range_pct. Toda vela cabe
    en el rango del día, así que no descarta ningún ticker que pudiera dar señal.
    Precio (min/max_price) sobre max_close, como find_spikers.
    Devuelve columnas: ticker, date, previous_day_close, gap_percentage (rango del día, %)."""
    d = Date.fromisoformat(str(date))
    prev = previous_trading_day(d)
    if prev is None:
        raise FileNotFoundError(f"No hay día previo descargado para {d}")
    t = pl.col("window_start").dt.time()
    prev_close = (
        pl.scan_parquet(day_file(prev)).filter(t < RTH_END)
        .group_by("ticker").agg(pl.col("close").sort_by("window_start").last().alias("previous_day_close"))
    )
    day = (
        pl.scan_parquet(day_file(d)).filter(t < RTH_END)
        .group_by("ticker").agg(pl.col("close").max().alias("max_close"),
                                pl.col("high").max().alias("day_high"), pl.col("low").min().alias("day_low"))
    )
    return (
        day.join(prev_close, on="ticker")
        .filter((pl.col("day_low") > 0) & (pl.col("previous_day_close") > 0))
        .with_columns(gap_percentage=(pl.col("day_high") / pl.col("day_low") - 1) * 100)
        .filter((pl.col("gap_percentage") >= min_range_pct)
                & pl.col("max_close").is_between(min_price, max_price))
        .select("ticker", pl.lit(d).alias("date"), "previous_day_close", "gap_percentage")
        .sort("gap_percentage", descending=True)
        .collect()
    )


# ------------------------------------------------------- helpers de trades (pybroker)

def day_context(bars: pl.DataFrame) -> dict:
    """Premarket high/low y high/low of day (sesión regular) de un ticker-día, con la hora del
    premarket high y del HOD (inicio de la vela; la primera si hay empate). Se llama
    siempre con velas de 1 minuto. None si el tramo no tiene velas."""
    bars = bars.sort("window_start")
    t = bars["window_start"].dt.time()
    pre = bars.filter(t < RTH_START)
    reg = bars.filter((t >= RTH_START) & (t < RTH_END))
    out = {k: None for k in ("premarket_high", "premarket_high_time", "premarket_low", "hod", "hod_time", "lod")}
    if not pre.is_empty():
        i = int(pre["high"].arg_max())
        out.update(premarket_high=float(pre["high"][i]), premarket_high_time=pre["window_start"][i],
                   premarket_low=float(pre["low"].min()))
    if not reg.is_empty():
        i = int(reg["high"].arg_max())
        out.update(hod=float(reg["high"][i]), hod_time=reg["window_start"][i], lod=float(reg["low"].min()))
    return out


def stop_and_target(entry_price: float, side: str, risk_prct: float,
                    target_prct: float | None) -> tuple[float, float | None]:
    sign = 1 if side == "short" else -1
    stop = entry_price * (1 + sign * risk_prct / 100)
    target = None if target_prct is None else entry_price * (1 - sign * target_prct / 100)
    return stop, target


def make_trade(**fields) -> dict:
    """Devuelve un dict con todas las columnas de TRADE_SCHEMA (las ausentes en None)."""
    return {k: fields.get(k) for k in TRADE_SCHEMA}
