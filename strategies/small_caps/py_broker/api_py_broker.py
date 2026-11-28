"""API HTTP (FastAPI) de los trades y stats de las estrategias py_broker, para un dashboard.

Lee los trades de 1 acción de TODAS las familias de estrategias
(strategies/<familia>/results/backtest/<estr>_py_broker/, ver strategies/results.py: small_caps,
futures, ...) y calcula la cuenta (equity_py_broker) AL VUELO con los parámetros de cada petición: cambiar el
capital, el riesgo, el sizing o las comisiones no requiere volver a correr el backtest.
Los parámetros de la estrategia (gap / risk / target / timeframe / stops) solo pueden ser los
que ya tienen backtest (ver /catalog).

Endpoints (todos GET, JSON; documentación interactiva en /docs):
  /health
  /catalog                  estrategias (con su familia), params, timeframes, stops y periodos
  /files                    todos los ficheros de trades que existen (familia, estrategia, params,
                            timeframe, stops, periodo, ruta, tamaño, filas)
  /files/download           descarga un fichero de trades (parquet o csv)
  /backtest/summary         stats por periodo del backtest (1 acción): summary.parquet de todas las familias
  /trades                   trades de 1 acción con filtros y paginación
  /equity                   stats completas + curva de equity (+ trades con tamaño) de una cuenta,
                            equity diario y comparación con buy & hold de `benchmark` (IWM, SPY...)
  /benchmark                buy & hold de un símbolo (equity diario + stats)
  /equity/sweep             stats para varios valores de riesgo a la vez (comparar)
  /bars                     velas de un ticker-día + sus trades (gráfico de un trade)
  /analysis                 análisis profundo de una cuenta: P&L por día/mes/año, estacionalidad,
                            desglose por hora/día/precio/gap/volumen/salida, distribución de R,
                            drawdowns, métricas móviles y régimen contra el buy & hold
  /portfolio                varias estrategias a la vez: curvas, stats, cartera combinada y
                            matriz de correlación (incluido el buy & hold)

Uso (desde la raíz del proyecto):
    python -m strategies.small_caps.py_broker.api_py_broker [--host 127.0.0.1] [--port 8000]
    make api [HOST=127.0.0.1] [PORT=8000]
"""

from __future__ import annotations

import argparse
import math
from datetime import date as Date
from functools import lru_cache
from pathlib import Path
from typing import Literal

import polars as pl
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.middleware.cors import CORSMiddleware

from strategies.small_caps.daily_stats import stats_file
from strategies.small_caps.engine import load_tickers
from strategies.small_caps.pipeline import tradable_days
from strategies.small_caps.py_broker import analysis_py_broker as an
from strategies.small_caps.py_broker.equity_py_broker import (SECTIONS, SIZINGS, Account, daily_equity,
                                                              load_periods, period_bounds, simulate, stats)
from strategies.results import STRATEGIES_DIR, families, find_strategy, results_dir, strategy_dirs, split_trade_name, trade_files

Stops = Literal["touch", "intrabar"]
Sizing = Literal["compound", "fixed"]
assert set(SIZINGS) == {"compound", "fixed"}

app = FastAPI(title="strategies py_broker", version="1.1",
              description="Trades y stats de las estrategias py_broker (1 acción) y simulación de cuenta.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])


# --------------------------------------------------------------------------- datos (con caché)

def _folder(strategy: str, params: str, timeframe: str) -> Path:
    found = find_strategy(strategy) if strategy.endswith("_py_broker") else None
    folder = found[1] / params / timeframe if found else None
    if folder is None or not folder.is_dir():
        raise HTTPException(404, f"sin backtest para {strategy}/{params}/{timeframe} (ver /catalog)")
    return folder


def _stamp(folder: Path) -> tuple:
    """Firma de los ficheros del directorio: invalida la caché si el backtest se rehace."""
    return tuple((f.name, f.stat().st_mtime_ns) for f in sorted(folder.glob("*.parquet")))


@lru_cache(maxsize=32)
def _periods_cached(folder: str, stops: str, stamp: tuple) -> dict[str, pl.DataFrame]:
    return load_periods(Path(folder), stops)


def periods_of(strategy: str, params: str, timeframe: str, stops: str) -> dict[str, pl.DataFrame]:
    folder = _folder(strategy, params, timeframe)
    out = _periods_cached(str(folder), stops, _stamp(folder))
    if not out:
        raise HTTPException(404, f"sin trades stops={stops} en {folder}")
    return out


def trades_of(strategy: str, params: str, timeframe: str, stops: str, period: str) -> pl.DataFrame:
    ps = periods_of(strategy, params, timeframe, stops)
    if period not in ps:
        raise HTTPException(404, f"periodo '{period}' no existe; disponibles: {', '.join(ps)}")
    return ps[period]


@lru_cache(maxsize=1)
def _days() -> tuple[Date, ...]:
    return tuple(tradable_days())


def parse_params(tag: str) -> dict:
    """gap50_risk35_tp100 -> {gap: 50, risk: 35, target: 100}; tpeod -> target None;
    _ibs0.2 -> ibs 0.2."""
    out = {}
    for part in tag.split("_"):
        for key, prefix in (("gap", "gap"), ("risk", "risk"), ("target", "tp"), ("ibs", "ibs")):
            if part.startswith(prefix):
                v = part[len(prefix):]
                try:
                    out[key] = None if v == "eod" else float(v)
                except ValueError:
                    pass
                break
    return out


def records(df: pl.DataFrame) -> list[dict]:
    """DataFrame -> lista de dicts JSON-safe (NaN/inf -> null)."""
    floats = [c for c, t in df.schema.items() if t.is_float()]
    if floats:
        df = df.with_columns(pl.when(pl.col(c).is_finite()).then(pl.col(c)).alias(c) for c in floats)
    return df.to_dicts()


def clean(d: dict) -> dict:
    return {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in d.items()}


def filter_trades(t: pl.DataFrame, ticker: str | None, date_from: Date | None, date_to: Date | None,
                  exit_reason: str | None) -> pl.DataFrame:
    if ticker:
        t = t.filter(pl.col("ticker") == ticker.upper())
    if date_from:
        t = t.filter(pl.col("date") >= date_from)
    if date_to:
        t = t.filter(pl.col("date") <= date_to)
    if exit_reason:
        t = t.filter(pl.col("exit_reason") == exit_reason)
    return t


def page(df: pl.DataFrame, limit: int, offset: int, sort: str | None, desc: bool) -> dict:
    if sort:
        if sort not in df.columns:
            raise HTTPException(400, f"columna de orden '{sort}' no existe")
        df = df.sort(sort, descending=desc, nulls_last=True)
    return {"total": df.height, "offset": offset, "limit": limit,
            "rows": records(df.slice(offset, limit))}


# --------------------------------------------------------------------------- endpoints

@app.get("/health")
def health():
    return {"ok": True, "families": families(), "strategies": len(strategy_dirs())}


@app.get("/catalog")
def catalog():
    """Combinaciones con backtest: estrategia, params (y sus valores), timeframe, stops, periodos."""
    out = []
    for family, sdir in strategy_dirs():
        for pdir in sorted(p for p in sdir.iterdir() if p.is_dir()):
            for tdir in sorted(p for p in pdir.iterdir() if p.is_dir()):
                files = [split_trade_name(f.name) for f in tdir.glob("*_py_broker.parquet")]
                for stops in ("touch", "intrabar"):
                    names = [p for p, s in files if s == stops]
                    if not names:
                        continue
                    periods = sorted(names) + ["FULL"]
                    out.append({"family": family, "strategy": sdir.name, "params": pdir.name, **parse_params(pdir.name),
                                "timeframe": tdir.name, "stops": stops, "periods": periods})
    return {"combinations": out, "sizings": list(SIZINGS),
            "stat_sections": SECTIONS}


@lru_cache(maxsize=512)
def _file_rows(path: str, mtime: float) -> int:
    return pl.scan_parquet(path).select(pl.len()).collect().item()


@app.get("/files")
def files(family: str | None = None, strategy: str | None = None, params: str | None = None,
          timeframe: str | None = None, stops: Stops | None = None, period: str | None = None):
    """Todos los ficheros de trades del backtest, de todas las familias. Cada fila trae la
    consulta para leerlo con /trades y la URL para descargarlo con /files/download."""
    out = []
    for f in trade_files():
        if any(v is not None and f[k] != v for k, v in (("family", family), ("strategy", strategy),
               ("params", params), ("timeframe", timeframe), ("stops", stops), ("period", period))):
            continue
        q = f"strategy={f['strategy']}&params={f['params']}&timeframe={f['timeframe']}&stops={f['stops']}"
        out.append({**f, "rows": _file_rows(str(STRATEGIES_DIR.parent / f["path"]), f["modified"]),
                    "trades_url": f"/trades?{q}&period={f['period']}",
                    "download_url": f"/files/download?path={f['path']}"})
    return {"files": out, "families": families()}


@app.get("/files/download")
def files_download(path: str, format: Literal["parquet", "csv"] = "parquet"):
    """Descarga un fichero de trades listado en /files (solo dentro de strategies/*/results/backtest)."""
    f = (STRATEGIES_DIR.parent / path).resolve()
    allowed = {(STRATEGIES_DIR.parent / x["path"]).resolve() for x in trade_files()}
    if f not in allowed:
        raise HTTPException(404, "fichero no encontrado (ver /files)")
    if format == "parquet":
        return FileResponse(f, media_type="application/vnd.apache.parquet", filename=f.name)
    csv = pl.read_parquet(f).write_csv()
    return Response(csv, media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{f.stem}.csv"'})


@app.get("/backtest/summary")
def backtest_summary(strategy: str | None = None, params: str | None = None,
                     timeframe: str | None = None, phase: str | None = None):
    """Stats por periodo del backtest de 1 acción (results/backtest/summary.parquet)."""
    parts = [pl.read_parquet(f).with_columns(family=pl.lit(fam))
             for fam in families() if (f := results_dir(fam) / "backtest" / "summary.parquet").exists()]
    if not parts:
        raise HTTPException(404, "no hay summary.parquet en ninguna familia (corre antes un backtest)")
    s = pl.concat(parts, how="diagonal_relaxed").filter(pl.col("strategy").str.contains("_py_broker"))
    for col, v in (("strategy", strategy), ("params", params), ("timeframe", timeframe),
                   ("phase", phase.upper() if phase else None)):
        if v:
            s = s.filter(pl.col(col) == v)
    return {"rows": records(s)}


@app.get("/trades")
def trades(strategy: str, params: str, timeframe: str = "15min", period: str = "FULL",
           stops: Stops = "touch", ticker: str | None = None, date_from: Date | None = None,
           date_to: Date | None = None, exit_reason: str | None = None,
           sort: str | None = "entry_time", desc: bool = False,
           limit: int = Query(500, ge=1, le=50_000), offset: int = Query(0, ge=0)):
    """Trades de 1 acción (todas las columnas de análisis + pb_*)."""
    t = filter_trades(trades_of(strategy, params, timeframe, stops, period),
                      ticker, date_from, date_to, exit_reason)
    return page(t, limit, offset, sort, desc)


def _account(initial_equity: float, risk_pct: float | None, risk_usd: float | None, sizing: str,
             commission_per_share: float, commission_min: float, commission_max_pct: float) -> Account:
    if risk_pct is None and risk_usd is None:
        risk_pct = 1.0
    try:
        return Account(initial_equity, sizing, None if risk_usd is not None else risk_pct, risk_usd,
                       commission_per_share, commission_min, commission_max_pct)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def filter_universe(t: pl.DataFrame, price_min: float | None = None, price_max: float | None = None,
                    gap_min: float | None = None, gap_max: float | None = None) -> pl.DataFrame:
    """Filtra los trades ANTES de simular la cuenta por precio de entrada ($) y gap de entrada
    (gap_from_prev_day = entrada vs cierre previo, %). Ambos se conocen al entrar: sin lookahead."""
    for col, lo, hi in (("entry_price", price_min, price_max), ("gap_from_prev_day", gap_min, gap_max)):
        if lo is not None:
            t = t.filter(pl.col(col) >= lo)
        if hi is not None:
            t = t.filter(pl.col(col) <= hi)
    return t


def _run_equity(strategy, params, timeframe, period, stops, acct, date_from, date_to,
                universe: dict | None = None):
    """Simulación cacheada: el dashboard pide /equity, /analysis y la tabla con los mismos
    parámetros; la caché se invalida si cambian los ficheros del backtest."""
    folder = _folder(strategy, params, timeframe)
    return _run_equity_cached(strategy, params, timeframe, period, stops, acct, date_from, date_to,
                              tuple(sorted((universe or {}).items())), _stamp(folder))


@lru_cache(maxsize=24)
def _run_equity_cached(strategy, params, timeframe, period, stops, acct, date_from, date_to,
                       universe: tuple, stamp: tuple):
    universe = dict(universe)
    t = trades_of(strategy, params, timeframe, stops, period)
    days = list(_days())
    start, end = period_bounds(period, t, days)
    t = filter_universe(filter_trades(t, None, date_from, date_to, None), **(universe or {}))
    start, end = max(start, date_from or start), min(end, date_to or end)
    ledger, curve = simulate(t, acct)
    st = clean(stats(ledger, curve, acct, start, end, days))
    return ledger, curve, st, start, end


# --------------------------------------------------------------------------- buy & hold

@lru_cache(maxsize=16)
def _closes(symbol: str, n_days: int) -> pl.DataFrame:
    """Cierre de la sesión regular (rth_close de daily_stats) de `symbol` en todos los días."""
    files = [f for f in (stats_file(d) for d in _days()) if f.exists()]
    return (pl.scan_parquet(files, extra_columns="ignore", missing_columns="insert")
            .filter(pl.col("ticker") == symbol)
            .select("date", pl.col("rth_close").alias("close")).drop_nulls().collect().sort("date"))


def _risk_stats(eq: pl.Series, init: float, start: Date, end: Date) -> dict:
    rets = eq / eq.shift(1, fill_value=init) - 1
    std = rets.std() if len(rets) > 1 else None
    down = math.sqrt((rets.clip(upper_bound=0) ** 2).mean()) if len(rets) else 0.0
    peak = eq.cum_max()
    final = float(eq[-1]) if len(eq) else init
    years = max((end - start).days, 1) / 365.25
    return {
        "final_equity": final, "net_pnl_usd": final - init, "total_return_pct": (final / init - 1) * 100,
        "cagr_pct": ((final / init) ** (1 / years) - 1) * 100 if final > 0 else -100.0,
        "max_drawdown_usd": float((peak - eq).max() or 0), "max_drawdown_pct": float((1 - eq / peak).max() or 0) * 100,
        "annual_volatility_pct": float(std * math.sqrt(252) * 100) if std else None,
        "sharpe": float(rets.mean() / std * math.sqrt(252)) if std else None,
        "sortino": float(rets.mean() / down * math.sqrt(252)) if down else None,
        "best_day_pct": float(rets.max() * 100) if len(rets) else None,
        "worst_day_pct": float(rets.min() * 100) if len(rets) else None,
    }


def buy_and_hold(symbol: str, init: float, start: Date, end: Date, acct: Account | None = None) -> dict:
    """Compra `symbol` al cierre del primer día de [start, end] con todo el capital (acciones enteras,
    comisión de entrada) y lo mantiene. Precio sin ajustar por dividendos (retorno de precio)."""
    symbol = symbol.upper()
    c = _closes(symbol, len(_days())).filter(pl.col("date").is_between(start, end))
    if c.is_empty():
        raise HTTPException(404, f"sin cierres de {symbol} entre {start} y {end}")
    p0 = float(c["close"][0])
    fee = acct.commission(int(init // p0), p0) if acct else 0.0
    shares = int((init - fee) // p0)
    cash = init - fee - shares * p0
    c = c.with_columns(equity=cash + shares * pl.col("close")).with_columns(
        drawdown_pct=(pl.col("equity") / pl.col("equity").cum_max() - 1) * 100)
    return {"symbol": symbol, "shares": shares, "entry_price": p0, "entry_date": c["date"][0],
            "daily": c, "stats": clean(_risk_stats(c["equity"], init, start, end))}


def comparison(strategy_daily: pl.DataFrame, bench_daily: pl.DataFrame, init: float) -> dict:
    """Correlación, beta, alpha anual y meses en que la estrategia supera al buy & hold."""
    j = strategy_daily.select("date", s="equity").join(bench_daily.select("date", b="equity"), on="date").sort("date")
    if j.height < 3:
        return {}
    j = j.with_columns(rs=pl.col("s") / pl.col("s").shift(1, fill_value=init) - 1,
                       rb=pl.col("b") / pl.col("b").shift(1, fill_value=init) - 1)
    var_b = j["rb"].var()
    beta = float(j.select(pl.cov("rs", "rb"))[0, 0] / var_b) if var_b else None
    corr = j.select(pl.corr("rs", "rb"))[0, 0]
    alpha = (j["rs"].mean() - beta * j["rb"].mean()) * 252 * 100 if beta is not None else None
    m = (j.group_by(pl.col("date").dt.strftime("%Y-%m").alias("m")).agg(pl.col("s").last(), pl.col("b").last())
         .sort("m").with_columns(ms=pl.col("s") / pl.col("s").shift(1, fill_value=init) - 1,
                                 mb=pl.col("b") / pl.col("b").shift(1, fill_value=init) - 1))
    return clean({
        "correlation": float(corr) if corr is not None else None, "beta": beta, "alpha_annual_pct": alpha,
        "excess_return_pct": float((j["s"][-1] - j["b"][-1]) / init * 100),
        "months_outperformed_pct": float((m["ms"] > m["mb"]).mean() * 100),
    })


@app.get("/benchmark")
def benchmark(symbol: str = "IWM", start: Date | None = None, end: Date | None = None,
              initial_equity: float = Query(25_000, gt=0)):
    """Buy & hold de `symbol` (equity diario y stats) entre start y end."""
    days = _days()
    b = buy_and_hold(symbol, initial_equity, start or days[0], end or days[-1])
    return {**{k: v for k, v in b.items() if k != "daily"}, "daily": records(b["daily"])}


@app.get("/equity")
def equity(strategy: str, params: str, timeframe: str = "15min", period: str = "FULL",
           stops: Stops = "touch", initial_equity: float = Query(25_000, gt=0),
           risk_pct: float | None = Query(None, gt=0), risk_usd: float | None = Query(None, gt=0),
           sizing: Sizing = "compound", commission_per_share: float = Query(0.005, ge=0),
           commission_min: float = Query(1.0, ge=0), commission_max_pct: float = Query(1.0, ge=0),
           date_from: Date | None = None, date_to: Date | None = None,
           price_min: float | None = Query(None, ge=0, description="precio de entrada mínimo ($)"),
           price_max: float | None = Query(None, ge=0, description="precio de entrada máximo ($)"),
           gap_min: float | None = Query(None, description="gap de entrada mínimo (%)"),
           gap_max: float | None = Query(None, description="gap de entrada máximo (%)"),
           benchmark: str | None = Query("IWM", description="símbolo del buy & hold; vacío = sin comparación"),
           include_curve: bool = True, curve_points: int = Query(2000, ge=0, le=100_000),
           include_trades: bool = False, trade_ticker: str | None = None,
           trade_status: Literal["taken", "skipped"] | None = None,
           trade_exit_reason: str | None = None, sort: str | None = "entry_time", desc: bool = False,
           limit: int = Query(500, ge=1, le=50_000), offset: int = Query(0, ge=0)):
    """Simula la cuenta con estos parámetros: stats completas, curva de equity (diezmada a
    `curve_points`, 0 = todos los puntos) y, si include_trades, los trades con tamaño y P&L en $
    (status taken/skipped, shares, net_pnl_usd, r_multiple, equity_at_entry...)."""
    acct = _account(initial_equity, risk_pct, risk_usd, sizing, commission_per_share,
                    commission_min, commission_max_pct)
    universe = dict(price_min=price_min, price_max=price_max, gap_min=gap_min, gap_max=gap_max)
    ledger, curve, st, start, end = _run_equity(strategy, params, timeframe, period, stops, acct,
                                                date_from, date_to, universe)
    daily = daily_equity(curve, acct.initial_equity, start, end, list(_days())).with_columns(
        drawdown_pct=(pl.col("equity") / pl.col("equity").cum_max() - 1) * 100)
    out = {"strategy": strategy, "params": params, "timeframe": timeframe, "period": period,
           "stops": stops, "account": acct.tag, "start": start, "end": end, "stats": st,
           "daily": records(daily)}
    if benchmark:
        try:
            b = buy_and_hold(benchmark, acct.initial_equity, start, end, acct)
            out["benchmark"] = {**{k: v for k, v in b.items() if k != "daily"}, "daily": records(b["daily"])}
            out["comparison"] = comparison(daily, b["daily"], acct.initial_equity)
        except HTTPException as e:
            out["benchmark_error"] = e.detail
    if include_curve:
        c = curve.with_columns(drawdown_pct=(pl.col("equity") / pl.col("equity").cum_max() - 1) * 100)
        if curve_points and c.height > curve_points:
            step = math.ceil(c.height / curve_points)
            # conserva el último punto y el valle del drawdown
            keep = set(range(0, c.height, step)) | {c.height - 1, int(c["drawdown_pct"].arg_min())}
            c = c.with_row_index("_i").filter(pl.col("_i").is_in(sorted(keep))).drop("_i")
        out["curve"] = records(c)
    if include_trades:
        lg = filter_trades(ledger, trade_ticker, None, None, trade_exit_reason)
        if trade_status:
            lg = lg.filter(pl.col("status") == trade_status)
        out["trades"] = page(lg, limit, offset, sort, desc)
    return out


@app.get("/equity/sweep")
def equity_sweep(strategy: str, params: str, timeframe: str = "15min", period: str = "FULL",
                 stops: Stops = "touch", initial_equity: float = Query(25_000, gt=0),
                 risk_pct: list[float] = Query([0.25, 0.5, 1, 2]),
                 sizing: Sizing = "compound", commission_per_share: float = Query(0.005, ge=0),
                 commission_min: float = Query(1.0, ge=0), commission_max_pct: float = Query(1.0, ge=0),
                 date_from: Date | None = None, date_to: Date | None = None,
                 price_min: float | None = Query(None, ge=0, description="precio de entrada mínimo ($)"),
                 price_max: float | None = Query(None, ge=0, description="precio de entrada máximo ($)"),
                 gap_min: float | None = Query(None, description="gap de entrada mínimo (%)"),
                 gap_max: float | None = Query(None, description="gap de entrada máximo (%)")):
    """Stats para varios riesgos (?risk_pct=0.5&risk_pct=1&risk_pct=2) con el resto igual."""
    rows = []
    for r in risk_pct:
        acct = _account(initial_equity, r, None, sizing, commission_per_share, commission_min,
                        commission_max_pct)
        _, _, st, _, _ = _run_equity(strategy, params, timeframe, period, stops, acct, date_from, date_to,
                                     dict(price_min=price_min, price_max=price_max,
                                          gap_min=gap_min, gap_max=gap_max))
        rows.append({"account": acct.tag, **st})
    return {"strategy": strategy, "params": params, "timeframe": timeframe, "period": period,
            "stops": stops, "rows": rows}


# --------------------------------------------------------------------------- análisis

class SimParams:
    """Parámetros de cuenta y filtros comunes a /analysis y /portfolio."""

    def __init__(self, period: str = "FULL", initial_equity: float = Query(25_000, gt=0),
                 risk_pct: float | None = Query(None, gt=0), risk_usd: float | None = Query(None, gt=0),
                 sizing: Sizing = "compound", commission_per_share: float = Query(0.005, ge=0),
                 commission_min: float = Query(1.0, ge=0), commission_max_pct: float = Query(1.0, ge=0),
                 date_from: Date | None = None, date_to: Date | None = None,
                 price_min: float | None = Query(None, ge=0), price_max: float | None = Query(None, ge=0),
                 gap_min: float | None = None, gap_max: float | None = None,
                 benchmark: str | None = Query("SPY", description="buy & hold de referencia; vacío = ninguno")):
        self.period, self.date_from, self.date_to = period, date_from, date_to
        self.benchmark = (benchmark or "").strip().upper() or None
        self.universe = dict(price_min=price_min, price_max=price_max, gap_min=gap_min, gap_max=gap_max)
        self.acct_args = (initial_equity, risk_pct, risk_usd, sizing, commission_per_share,
                          commission_min, commission_max_pct)

    def account(self, initial_equity: float | None = None) -> Account:
        a = list(self.acct_args)
        if initial_equity is not None:
            a[0] = initial_equity
        return _account(*a)

    def run(self, strategy: str, params: str, timeframe: str, stops: str, acct: Account):
        return _run_equity(strategy, params, timeframe, self.period, stops, acct,
                           self.date_from, self.date_to, self.universe)


def _bench(symbol: str | None, init: float, start: Date, end: Date, acct: Account) -> tuple[dict | None, str | None]:
    if not symbol:
        return None, None
    try:
        return buy_and_hold(symbol, init, start, end, acct), None
    except HTTPException as e:
        return None, e.detail


def _recs(x):
    """Convierte (recursivamente) DataFrames a listas JSON-safe."""
    if isinstance(x, pl.DataFrame):
        return records(x)
    if isinstance(x, dict):
        return {k: _recs(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_recs(v) for v in x]
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


@app.get("/analysis")
def analysis(strategy: str, params: str, timeframe: str = "15min", stops: Stops = "touch",
             window: int = Query(63, ge=5, le=504, description="ventana móvil en días hábiles"),
             sp: SimParams = Depends()):
    """Análisis profundo de la cuenta simulada (mismos parámetros que /equity; benchmark por
    defecto SPY): calendario de P&L, estacionalidad, desglose de trades, distribución de R y de
    retornos diarios, concentración, drawdowns, métricas móviles, dispersión y régimen de mercado."""
    acct = sp.account()
    ledger, curve, st, start, end = sp.run(strategy, params, timeframe, stops, acct)
    daily = daily_equity(curve, acct.initial_equity, start, end, list(_days()))
    init = acct.initial_equity
    per = an.periodic(daily, init, ledger)
    b, b_err = _bench(sp.benchmark, init, start, end, acct)
    bd = b["daily"] if b else None
    out = {
        "strategy": strategy, "params": params, "timeframe": timeframe, "period": sp.period,
        "account": acct.tag, "start": start, "end": end, "window": window,
        "calendar": per, "seasonality": an.seasonality(per["monthly"]),
        "breakdown": an.breakdown(ledger), "top_tickers": an.top_tickers(ledger),
        "concentration": an.concentration(ledger), "r_histogram": an.r_histogram(ledger),
        "return_histogram": an.return_histogram(daily, init),
        "drawdowns": an.drawdown_periods(daily), "rolling": an.rolling(daily, bd, init, window),
        "benchmark": None, "benchmark_error": b_err,
    }
    if b:
        bper = an.periodic(bd.select("date", "equity"), init)
        out["benchmark"] = {
            "symbol": b["symbol"], "stats": b["stats"],
            "monthly": bper["monthly"].select("year", "month", "return_pct"),
            "yearly": bper["yearly"].select("year", "return_pct"),
            "comparison": comparison(daily, bd, init),
            "scatter": an.scatter(daily, bd, init), "regime": an.regime(daily, bd, init),
        }
    return _recs(out)


@app.get("/portfolio")
def portfolio(combo: list[str] = Query(..., description="strategy|params|timeframe|stops (repetible)"),
              allocation: Literal["split", "full"] = Query(
                  "split", description="split: el capital se reparte a partes iguales; full: cada "
                                       "estrategia con todo el capital (solo comparar, la cartera suma)"),
              sp: SimParams = Depends()):
    """Compara varias estrategias con la misma cuenta y las combina en una cartera.

    Cada estrategia se simula en su propia subcuenta (no comparten buying power). La cartera es
    la suma diaria de las subcuentas; con allocation=split su capital inicial es el del panel."""
    if not 1 <= len(combo) <= 8:
        raise HTTPException(400, "elige entre 1 y 8 estrategias")
    parts = []
    for c in combo:
        try:
            strategy, params, timeframe, stops = c.split("|")
        except ValueError as e:
            raise HTTPException(400, f"combo '{c}' debe ser strategy|params|timeframe|stops") from e
        parts.append((c, strategy, params, timeframe, stops))
    if len({p[0] for p in parts}) != len(parts):
        raise HTTPException(400, "estrategias repetidas")
    total = sp.acct_args[0]
    each = total / len(parts) if allocation == "split" else total
    runs = []
    for key, strategy, params, timeframe, stops in parts:
        acct = sp.account(each)
        ledger, curve, st, start, end = sp.run(strategy, params, timeframe, stops, acct)
        runs.append((key, acct, curve, st, start, end))
    start, end = min(r[4] for r in runs), max(r[5] for r in runs)
    days = list(_days())
    series, inits, items = {}, {}, []
    for key, acct, curve, st, _, _ in runs:
        d = daily_equity(curve, acct.initial_equity, start, end, days)
        series[key], inits[key] = d, acct.initial_equity
        items.append({"key": key, "stats": st,
                      "daily": d.with_columns(return_pct=(pl.col("equity") / acct.initial_equity - 1) * 100)})
    combined = None
    for d in series.values():
        combined = d if combined is None else combined.join(d, on="date", suffix="_r").select(
            "date", equity=pl.col("equity") + pl.col("equity_r"))
    init_total = each * len(parts)
    pstats = an.portfolio_stats(combined, init_total)
    pstats["trades"] = sum(r[3].get("trades") or 0 for r in runs)
    out_series, out_inits = dict(series), dict(inits)
    b, b_err = _bench(sp.benchmark, init_total, start, end, sp.account(init_total))
    bench = None
    if b:
        bd = b["daily"].select("date", "equity")
        out_series[b["symbol"]], out_inits[b["symbol"]] = bd, init_total
        bench = {"symbol": b["symbol"], "stats": an.portfolio_stats(bd, init_total),
                 "daily": bd.with_columns(return_pct=(pl.col("equity") / init_total - 1) * 100)}
    if len(parts) > 1:
        out_series["Cartera"], out_inits["Cartera"] = combined, init_total
    corr = an.correlation_matrix(out_series, out_inits)
    cdaily = combined.with_columns(return_pct=(pl.col("equity") / init_total - 1) * 100,
                                   drawdown_pct=(pl.col("equity") / pl.col("equity").cum_max() - 1) * 100)
    return _recs({
        "start": start, "end": end, "allocation": allocation, "capital_per_strategy": each,
        "items": items, "combined": {"stats": pstats, "daily": cdaily,
                                     "monthly": an.periodic(combined, init_total)["monthly"]},
        "benchmark": bench, "benchmark_error": b_err, "correlation": corr,
    })


@app.get("/bars")
def bars(ticker: str, date: Date, timeframe: str = "15min", strategy: str | None = None,
         params: str | None = None, stops: Stops = "touch", trades_timeframe: str | None = None):
    """Velas OHLCV del ticker-día (04:00-20:00) y, si se indica estrategia+params, sus trades
    (del backtest en `trades_timeframe`, por defecto el mismo timeframe de las velas)."""
    ticker = ticker.upper()
    try:
        data = load_tickers(date, [ticker], timeframe)
    except FileNotFoundError as e:
        raise HTTPException(404, f"sin datos para {date} [{timeframe}]") from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if ticker not in data:
        raise HTTPException(404, f"{ticker} no tiene velas el {date} [{timeframe}]")
    out = {"ticker": ticker, "date": date, "timeframe": timeframe,
           "bars": records(data[ticker].sort("window_start").select(
               "window_start", "window_end", "open", "high", "low", "close", "volume"))}
    if strategy and params:
        t = filter_trades(trades_of(strategy, params, trades_timeframe or timeframe, stops, "FULL"),
                          ticker, date, date, None)
        out["trades"] = records(t.sort("entry_time"))
    return out


def main():
    import uvicorn
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--reload", action="store_true")
    args = ap.parse_args()
    uvicorn.run("strategies.small_caps.py_broker.api_py_broker:app", host=args.host, port=args.port,
                reload=args.reload)


if __name__ == "__main__":
    main()
