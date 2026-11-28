"""Motor común de las variantes py_broker de las estrategias de small caps.

Mismas reglas que strategies/small_caps/engine.py, pero la simulación la hace pybroker sobre
UN DataFrame con todos los tickers del día (portafolio compartido, 1 acción por trade):

  - Sin lookahead: la decisión se toma al CIERRE de una vela y la orden se llena al OPEN de la
    vela siguiente (buy_delay / sell_delay = 1 de pybroker).
  - Un solo trade abierto a la vez por ticker; se puede volver a entrar tras la salida.
  - Stops (`stop_mode`):
      touch     (defecto, igual que el motor propio) stop loss / take profit saltan cuando el
                high / low de una vela toca el nivel (la de entrada incluida; ambos en la misma
                vela = stop); salida al open de la vela siguiente.
      intrabar  stops nativos de pybroker (stop_loss_pct / stop_profit_pct): se disparan con
                high/low y llenan AL PRECIO DEL STOP en esa misma vela. pybroker NO revisa la
                vela de entrada.
  - Cierre forzado: tras la última vela mantenida (la que termina a más tardar en close_time),
    salida al open de la siguiente; si no hay siguiente (ticker ilíquido), al close de la
    última vela mantenida (exit_on_last_bar de pybroker).

Los trades salen con todas las columnas de TRADE_SCHEMA (las de nuestras estrategias, más el
contexto del día con velas de 1 minuto) y además las columnas propias de pybroker (`pb_*`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as Date, datetime, time
from typing import Callable

import pandas as pd
import polars as pl
import pybroker
from pybroker import ExecContext, PriceType, Strategy, StrategyConfig

from strategies.small_caps.engine import (TRADE_SCHEMA, TZ, day_context, load_tickers, make_trade,
                                          stop_and_target)

SUFFIX = "py_broker"


def file_suffix(spec: "PyBrokerSpec", stop_mode: str) -> list[str]:
    """Partes finales del nombre de un fichero de trades: [intrabar] [tag] py_broker."""
    return ((["intrabar"] if stop_mode == "intrabar" else []) + ([spec.file_tag] if spec.file_tag else [])
            + [SUFFIX])
STOP_MODES = ("touch", "intrabar")

# columnas precalculadas por (ticker, día) que la función de ejecución lee del ctx
SIGNAL_COLUMNS = ["gap_price", "entry_ok", "last_hold"]
pybroker.register_columns(SIGNAL_COLUMNS)
pybroker.disable_progress_bar()
pybroker.disable_logging()

# columnas propias de pybroker que se añaden a las de nuestras estrategias
PB_SCHEMA = {
    "stop_mode": pl.Utf8,             # touch | intrabar
    "pb_trade_id": pl.Int64,
    "pb_type": pl.Utf8,               # long | short
    "pb_shares": pl.Float64,
    "pb_entry": pl.Float64,           # precio de entrada según pybroker
    "pb_exit": pl.Float64,            # precio de salida según pybroker
    "pb_pnl": pl.Float64,             # P&L del trade ($, todas las acciones, sin comisiones)
    "pb_return_pct": pl.Float64,
    "pb_agg_pnl": pl.Float64,         # P&L acumulado del portafolio tras este trade
    "pb_bars": pl.Int64,              # velas mantenidas (calendario del portafolio)
    "pb_pnl_per_bar": pl.Float64,
    "pb_stop": pl.Utf8,               # loss | profit | null (stop nativo que cerró el trade)
    "pb_mae": pl.Float64,             # MAE de pybroker ($ por acción, <= 0)
    "pb_mfe": pl.Float64,             # MFE de pybroker ($ por acción, >= 0)
}
OUTPUT_SCHEMA = {**TRADE_SCHEMA, **PB_SCHEMA}

# columnas que TODO fichero de trades py_broker debe traer (se usan en el análisis de datos).
# premarket_high/_time quedan en null si el ticker no tuvo velas de premarket ese día.
ANALYSIS_COLUMNS = ["entry_time", "exit_time", "premarket_high", "premarket_high_time", "hod", "hod_time"]
assert set(ANALYSIS_COLUMNS) <= set(OUTPUT_SCHEMA)


def check_columns(trades: pl.DataFrame) -> pl.DataFrame:
    """Falla si faltan columnas de OUTPUT_SCHEMA (o sus tipos cambiaron); devuelve `trades`."""
    missing = [c for c in OUTPUT_SCHEMA if c not in trades.columns]
    if missing:
        raise ValueError(f"trades py_broker sin columnas obligatorias: {', '.join(missing)}")
    bad = [c for c, t in OUTPUT_SCHEMA.items() if trades.schema[c] != t]
    if bad:
        raise ValueError(f"trades py_broker con tipos distintos a OUTPUT_SCHEMA: {', '.join(bad)}")
    return trades


@dataclass(frozen=True)
class PyBrokerSpec:
    """Definición de una estrategia py_broker.

    entry_ok: expresión polars sobre las velas de un ticker-día (con columnas auxiliares
              next_start / next_end = window_start / window_end de la vela siguiente) que dice
              en qué velas puede darse la señal de entrada. La señal es
              entry_ok AND close > gap_price.
    file_tag: etiqueta que va en el nombre de los ficheros de trades, antes de _py_broker
              (W01_IS_..._hod_py_broker.parquet), para distinguirlos de los de otra estrategia.
    signal:   "gap"   (defecto) entry_ok AND close > previous_day_close * (1 + gap/100).
              Con `ibs` en el config (run_day(..., ibs=X)), además IBS de la vela de la señal
              (close - low) / (high - low) < X (vela sin rango, high == low: no hay señal).
              "range" entry_ok AND (high / low - 1) * 100 >= gap: el `gap` del config es el
              rango mínimo de UNA vela en %.
    hod_stop_prct: None = stop a risk_prct de la entrada. Con un valor (solo short), el stop es
              el MÁS CERCANO de entry * (1 + risk_prct/100) y HOD * (1 + hod_stop_prct/100),
              con HOD = máximo high desde la primera vela del día hasta la vela de la señal,
              y el precio de entrada si es mayor (sin lookahead). Solo stop_mode touch.
    """
    name: str                 # vertical_spike_py_broker
    base: str                 # vertical_spike (nombre en el config)
    side: str                 # short | long
    close_time: time          # la posición se mantiene en velas que terminan <= close_time
    prefilter: Callable       # find_spikers / find_gappers
    entry_ok: Callable[[], pl.Expr] = field(compare=False)
    hod_stop_prct: float | None = None
    signal: str = "gap"
    file_tag: str | None = None   # etiqueta en el nombre de los ficheros (ver strategies/results.py FILE_TAGS)


def trade_stop_and_target(spec: PyBrokerSpec, entry_price: float, hod: float | None,
                          risk_prct: float, target_prct: float | None) -> tuple[float, float | None]:
    """Stop y target de un trade (ver hod_stop_prct en PyBrokerSpec)."""
    stop, target = stop_and_target(entry_price, spec.side, risk_prct, target_prct)
    if spec.hod_stop_prct is not None:
        hod = max(hod or entry_price, entry_price)
        stop = min(stop, hod * (1 + spec.hod_stop_prct / 100))
    return stop, target


# ------------------------------------------------------------------------- datos

def prepare_bars(bars: pl.DataFrame, previous_day_close: float, gap_percentage: float,
                 spec: PyBrokerSpec, ibs: float | None = None) -> pl.DataFrame:
    """Velas de UN ticker-día (con window_end, ver load_tickers) + columnas de señal.

    Se calculan sobre el día completo y luego se quitan las velas que empiezan después de
    close_time: la última que queda es la de cierre forzado (o la última mantenida si no la
    hay), así exit_on_last_bar reproduce la salida al close del ticker ilíquido."""
    start_t = pl.col("window_start").dt.time()
    end_t = pl.col("window_end").dt.time()
    b = (
        bars.sort("window_start")
        .with_columns(next_start=pl.col("window_start").shift(-1),
                      next_end=pl.col("window_end").shift(-1),
                      held=(end_t <= spec.close_time) & (end_t > start_t))
        .with_columns(entry_ok=signal_ok(spec, gap_percentage, ibs).fill_null(False),
                      last_hold=pl.col("held") & ~pl.col("held").shift(-1).fill_null(False),
                      # con signal "range" la condición va en entry_ok: close > 0 siempre se cumple
                      gap_price=pl.lit(0.0 if spec.signal == "range"
                                       else previous_day_close * (1 + gap_percentage / 100)))
        .filter(start_t <= spec.close_time)
        .drop("next_start", "next_end")
    )
    return b


def signal_ok(spec: PyBrokerSpec, gap_percentage: float, ibs: float | None = None) -> pl.Expr:
    """entry_ok de la spec, más el rango de la vela si signal == "range" y el IBS de la vela
    < ibs si se pide."""
    if spec.signal == "gap":
        ok = spec.entry_ok()
    elif spec.signal == "range":
        rng = (pl.col("high") / pl.col("low") - 1) * 100
        ok = spec.entry_ok() & (pl.col("low") > 0) & (rng >= gap_percentage)
    else:
        raise ValueError(f"{spec.name}: signal '{spec.signal}' no soportada (gap | range)")
    if ibs is not None:
        span = pl.col("high") - pl.col("low")
        ok = ok & (span > 0) & ((pl.col("close") - pl.col("low")) / span < ibs)
    return ok


def to_pybroker_frame(bars: list[pl.DataFrame]) -> pd.DataFrame:
    """DataFrame largo (una fila por ticker y vela) en el formato de pybroker.
    Hora de Nueva York sin zona horaria (pybroker trabaja con fechas naive)."""
    return (
        pl.concat(bars)
        .select(date=pl.col("window_start").dt.replace_time_zone(None), symbol="ticker",
                open="open", high="high", low="low", close="close", volume="volume",
                gap_price="gap_price", entry_ok=pl.col("entry_ok").cast(pl.Int8),
                last_hold=pl.col("last_hold").cast(pl.Int8))
        .sort("symbol", "date")
        .to_pandas()
    )


# ------------------------------------------------------------ función de ejecución

def make_exec_fn(spec: PyBrokerSpec, risk_prct: float, target_prct: float | None,
                 stop_mode: str, journal: dict) -> Callable[[ExecContext], None]:
    """Función que pybroker llama en cada vela de cada ticker.

    journal[(ticker, entry_time naive)] guarda, por trade, stop, target y el motivo y la vela
    de la señal de salida (pybroker no registra por qué cerramos una posición nosotros)."""
    short = spec.side == "short"

    def exec_fn(ctx: ExecContext) -> None:
        s = ctx.session
        pos = ctx.short_pos() if short else ctx.long_pos()

        if pos is not None:
            t = s.get("open")
            if t is None:
                # primera vela con la posición: la entrada se llenó en el open de esta vela
                entry_price = float(pos.entries[0].price)
                # HOD conocido al decidir la entrada: velas hasta la de la señal (sin la actual)
                prev_highs = ctx.high[:-1]
                hod = float(prev_highs.max()) if len(prev_highs) else None
                stop, target = trade_stop_and_target(spec, entry_price, hod, risk_prct, target_prct)
                t = {"entry_price": entry_price, "stop": stop, "target": target,
                     "exit_reason": None, "exit_signal_time": None}
                s["open"] = t
                journal[(ctx.symbol, pd.Timestamp(ctx.dt))] = t
            if t["exit_reason"] is not None:
                return  # orden de salida ya enviada: se llena al open de la vela siguiente
            hi, lo = float(ctx.high[-1]), float(ctx.low[-1])
            hit_stop = hit_tp = False
            if stop_mode == "touch":
                hit_stop = hi >= t["stop"] if short else lo <= t["stop"]
                hit_tp = t["target"] is not None and (lo <= t["target"] if short else hi >= t["target"])
            last = ctx.last_hold[-1] == 1
            if hit_stop or hit_tp or last:
                t["exit_reason"] = "stop_loss" if hit_stop else "take_profit" if hit_tp else "eod"
                t["exit_signal_time"] = pd.Timestamp(ctx.dt)
                if short:
                    ctx.cover_all_shares()
                    ctx.cover_fill_price = PriceType.OPEN
                else:
                    ctx.sell_all_shares()
                    ctx.sell_fill_price = PriceType.OPEN
            return

        s["open"] = None  # sin posición: el trade anterior (si lo hubo) ya se cerró
        if ctx.entry_ok[-1] == 1 and ctx.close[-1] > ctx.gap_price[-1]:
            if short:
                ctx.sell_shares = 1
                ctx.sell_fill_price = PriceType.OPEN
            else:
                ctx.buy_shares = 1
                ctx.buy_fill_price = PriceType.OPEN
            if stop_mode == "intrabar":
                ctx.stop_loss_pct = risk_prct
                if target_prct is not None:
                    ctx.stop_profit_pct = target_prct

    exec_fn.__name__ = spec.name
    return exec_fn


# --------------------------------------------------------------------- ejecución

@dataclass
class DayRun:
    trades: pl.DataFrame                      # OUTPUT_SCHEMA
    bars: dict[str, pl.DataFrame]             # velas usadas por ticker (para gráficos)
    errors: list[str]


def empty_trades() -> pl.DataFrame:
    return pl.DataFrame(schema=OUTPUT_SCHEMA)


def run_day(spec: PyBrokerSpec, day: Date, timeframe: str, jobs: list[dict], gap_percentage: float,
            risk_prct: float, target_prct: float | None, stop_mode: str = "touch",
            ibs: float | None = None) -> DayRun:
    """Corre la estrategia con pybroker sobre todos los tickers de `jobs` de un día.
    jobs: dicts con ticker y previous_day_close (candidatos del pre-filtro)."""
    if stop_mode not in STOP_MODES:
        raise ValueError(f"stop_mode '{stop_mode}' no soportado: {', '.join(STOP_MODES)}")
    if spec.hod_stop_prct is not None and stop_mode != "touch":
        raise ValueError(f"{spec.name}: el stop por HOD solo funciona con stop_mode touch")
    errors: list[str] = []
    if not jobs:
        return DayRun(empty_trades(), {}, errors)
    data = load_tickers(day, [j["ticker"] for j in jobs], timeframe)
    bars: dict[str, pl.DataFrame] = {}
    pdc: dict[str, float] = {}
    for j in jobs:
        df = data.get(j["ticker"])
        if df is None or df.is_empty():
            errors.append(f"{j['ticker']} {day}: sin datos en el fichero del día")
            continue
        bars[j["ticker"]] = prepare_bars(df, j["previous_day_close"], gap_percentage, spec, ibs)
        pdc[j["ticker"]] = j["previous_day_close"]
    bars = {t: b for t, b in bars.items() if not b.is_empty()}
    if not bars:
        return DayRun(empty_trades(), bars, errors)

    config = StrategyConfig(
        initial_cash=100_000,
        round_fill_price=False,          # sin redondeo a centavos (precios de small caps)
        round_test_result=False,
        exit_on_last_bar=True,           # ticker ilíquido: sale al close de su última vela
        exit_cover_fill_price=PriceType.CLOSE,
        exit_sell_fill_price=PriceType.CLOSE,
    )
    journal: dict = {}
    strategy = Strategy(to_pybroker_frame(list(bars.values())),
                        start_date=datetime.combine(day, time.min),
                        end_date=datetime.combine(day, time.max), config=config)
    strategy.add_execution(make_exec_fn(spec, risk_prct, target_prct, stop_mode, journal), sorted(bars))
    result = strategy.backtest()
    if result is None or result.trades.empty:
        return DayRun(empty_trades(), bars, errors)

    pb_trades = result.trades.reset_index()
    tickers = sorted(pb_trades["symbol"].unique())
    one_min = load_tickers(day, tickers, "1min") if timeframe != "1min" else data
    context = {t: day_context(one_min[t]) if t in one_min else {} for t in tickers}

    rows = [
        _trade_row(spec, day, tr, bars[tr.symbol], journal, pdc[tr.symbol], gap_percentage,
                   risk_prct, target_prct, stop_mode, context[tr.symbol])
        for tr in pb_trades.itertuples(index=False)
    ]
    trades = check_columns(pl.DataFrame(rows, schema=OUTPUT_SCHEMA).sort("ticker", "entry_time"))
    return DayRun(trades, bars, errors)


def _trade_row(spec: PyBrokerSpec, day: Date, tr, bars: pl.DataFrame, journal: dict,
               previous_day_close: float, gap_percentage: float, risk_prct: float,
               target_prct: float | None, stop_mode: str, context: dict) -> dict:
    """Un trade de pybroker -> fila con las columnas de nuestras estrategias + las pb_*."""
    entry_ts, exit_ts = pd.Timestamp(tr.entry_date), pd.Timestamp(tr.exit_date)
    t = journal.get((tr.symbol, entry_ts), {})
    naive = bars.with_columns(naive=pl.col("window_start").dt.replace_time_zone(None))
    entry_bar = naive.filter(pl.col("naive") == entry_ts.to_pydatetime())
    exit_bar = naive.filter(pl.col("naive") == exit_ts.to_pydatetime())
    entry_time = entry_bar["window_start"][0]
    entry_price = float(tr.entry)
    exit_price = float(tr.exit)
    pb_stop = tr.stop if isinstance(tr.stop, str) else None  # pandas trae NaN/None si no hubo stop

    if pb_stop == "loss":
        reason = "stop_loss"
    elif pb_stop == "profit":
        reason = "take_profit"
    else:
        reason = t.get("exit_reason") or "eod"
    # salida en la misma vela de la señal = exit_on_last_bar al close: hora de cierre de la vela
    if t.get("exit_signal_time") == exit_ts and pb_stop is None:
        exit_time = exit_bar["window_end"][0]
    else:
        exit_time = exit_bar["window_start"][0]

    # MAE / MFE como el motor propio: high/low de las velas con la posición abierta + salida
    held = bars.filter((pl.col("window_start") >= entry_time) & (pl.col("window_start") < exit_time))
    short = spec.side == "short"
    highs = [entry_price, exit_price, *held["high"].to_list()]
    lows = [entry_price, exit_price, *held["low"].to_list()]
    worst, best = (max(highs), min(lows)) if short else (min(lows), max(highs))
    ret = (entry_price - exit_price) if short else (exit_price - entry_price)
    stop, target = stop_and_target(entry_price, spec.side, risk_prct, target_prct)
    stop = t.get("stop", stop)  # el que usó la ejecución (con hod_stop_prct, depende del HOD)

    row = make_trade(
        strategy=spec.name,
        ticker=tr.symbol,
        date=day,
        side=spec.side,
        previous_day_close=previous_day_close,
        gap_percentage=gap_percentage,
        gap_from_prev_day=(entry_price / previous_day_close - 1) * 100,
        entry_time=entry_time,
        entry_price=entry_price,
        stop_loss_price=stop,
        take_profit_price=target,
        exit_time=exit_time,
        exit_price=exit_price,
        exit_reason=reason,
        volume=float(bars.filter(pl.col("window_start") < entry_time)["volume"].sum()),
        MAE=abs(worst - entry_price) / entry_price * 100,
        MFE=abs(best - entry_price) / entry_price * 100,
        risk_prct=risk_prct,
        target_prct=target_prct,
        **context,
    )
    row["return"] = float(ret)
    row["ret_prct"] = float(ret / entry_price * 100)
    row.update(
        stop_mode=stop_mode,
        pb_trade_id=int(tr.id),
        pb_type=tr.type,
        pb_shares=float(tr.shares),
        pb_entry=entry_price,
        pb_exit=exit_price,
        pb_pnl=float(tr.pnl),
        pb_return_pct=float(tr.return_pct),
        pb_agg_pnl=float(tr.agg_pnl),
        pb_bars=int(tr.bars),
        pb_pnl_per_bar=float(tr.pnl_per_bar),
        pb_stop=pb_stop,
        pb_mae=float(tr.mae),
        pb_mfe=float(tr.mfe),
    )
    return row
