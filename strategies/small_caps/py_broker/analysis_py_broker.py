"""Análisis profundo de una cuenta simulada (equity_py_broker): P&L por día / mes / año,
desglose de trades por dimensión, distribución de R, periodos de drawdown, métricas móviles
contra un buy & hold y combinación de varias estrategias en una cartera.

Funciones puras sobre polars (sin HTTP): las usa api_py_broker en /analysis y /portfolio.

Convenciones:
  - `daily`: DataFrame [date, equity] con el equity realizado al cierre de cada día hábil
    (equity_py_broker.daily_equity). Los retornos diarios salen de ahí.
  - `ledger`: trades de simulate(); solo se analizan los ejecutados (status == taken).
  - El P&L en $ depende del sizing (con compound crece con la cuenta); R y ret_prct no, por eso
    el desglose da las dos cosas.
"""

from __future__ import annotations

import math
from datetime import time

import polars as pl

from strategies.small_caps.engine import RTH_START

RTH_END = time(16, 0)
WEEKDAYS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]

# límites de los cubos de cada dimensión numérica: [lo, hi)
BUCKETS = {
    "price": ("entry_price", [0, 1, 2, 3, 5, 10, 20], "$"),
    "gap": ("gap_from_prev_day", [-math.inf, 50, 75, 100, 150, 200, 300, 500], "%"),
    "volume": ("volume", [0, 100_000, 250_000, 500_000, 1_000_000, 2_500_000, 5_000_000, 10_000_000], ""),
}


def _f(x) -> float | None:
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


def with_returns(daily: pl.DataFrame, init: float) -> pl.DataFrame:
    """Añade pnl_usd y return_pct diarios (el primer día parte del capital inicial)."""
    prev = pl.col("equity").shift(1, fill_value=init)
    return daily.sort("date").with_columns(pnl_usd=pl.col("equity") - prev,
                                           return_pct=(pl.col("equity") / prev - 1) * 100)


# --------------------------------------------------------------------------- calendario

def periodic(daily: pl.DataFrame, init: float, ledger: pl.DataFrame | None = None) -> dict:
    """P&L y retorno por día, mes y año. Los trades se asignan al día de SALIDA (el equity es
    realizado: el P&L aparece cuando se cierra la posición)."""
    d = with_returns(daily, init)
    if ledger is not None:
        taken = ledger.filter(pl.col("status") == "taken").with_columns(date=pl.col("exit_time").dt.date())
        per_day = taken.group_by("date").agg(trades=pl.len(), wins=(pl.col("net_pnl_usd") > 0).sum())
        d = d.join(per_day, on="date", how="left").with_columns(pl.col("trades", "wins").fill_null(0))
    else:
        d = d.with_columns(trades=pl.lit(0, pl.UInt32), wins=pl.lit(0, pl.UInt32))

    def group(keys: list[pl.Expr]) -> pl.DataFrame:
        g = (d.group_by(keys, maintain_order=True)
             .agg(start_equity=(pl.col("equity") - pl.col("pnl_usd")).first(), end_equity=pl.col("equity").last(),
                  pnl_usd=pl.col("pnl_usd").sum(), trades=pl.col("trades").sum(), wins=pl.col("wins").sum(),
                  days=pl.len(), green_days=(pl.col("pnl_usd") > 0).sum(), red_days=(pl.col("pnl_usd") < 0).sum(),
                  best_day_pct=pl.col("return_pct").max(), worst_day_pct=pl.col("return_pct").min()))
        return g.with_columns(
            return_pct=(pl.col("end_equity") / pl.col("start_equity") - 1) * 100,
            win_rate=pl.when(pl.col("trades") > 0).then(pl.col("wins") / pl.col("trades") * 100),
        ).drop("wins")

    y, m = pl.col("date").dt.year().alias("year"), pl.col("date").dt.month().alias("month")
    return {"daily": d.drop("wins"), "monthly": group([y, m]), "yearly": group([y])}


def seasonality(monthly: pl.DataFrame) -> pl.DataFrame:
    """Retorno medio por mes del año (todos los años) y % de años en que el mes fue positivo."""
    return (monthly.group_by("month").agg(avg_return_pct=pl.col("return_pct").mean(),
                                          median_return_pct=pl.col("return_pct").median(),
                                          positive_pct=(pl.col("return_pct") > 0).mean() * 100,
                                          years=pl.len(), pnl_usd=pl.col("pnl_usd").sum())
            .sort("month").with_columns(label=pl.col("month").map_elements(lambda m: MONTHS[m - 1],
                                                                           return_dtype=pl.Utf8)))


# --------------------------------------------------------------------------- desglose

def _metrics() -> list[pl.Expr]:
    pnl, r = pl.col("net_pnl_usd"), pl.col("ret_prct")
    return [
        pl.len().alias("trades"),
        ((pnl > 0).mean() * 100).alias("win_rate"),
        pnl.sum().alias("net_pnl_usd"),
        pnl.mean().alias("avg_pnl_usd"),
        (pnl.filter(pnl > 0).sum() / -pnl.filter(pnl < 0).sum()).alias("profit_factor"),
        pl.col("r_multiple").mean().alias("avg_r"),
        pl.col("r_multiple").sum().alias("total_r"),
        r.mean().alias("avg_ret_prct"),
        (pl.col("exit_reason") == "stop_loss").mean().mul(100).alias("pct_stop_loss"),
    ]


def _bucket_label(edges: list[float], unit: str) -> list[str]:
    def fmt(v: float) -> str:
        if v >= 1_000_000:
            return f"{v / 1_000_000:g}M"
        if v >= 1_000:
            return f"{v / 1_000:g}k"
        return f"{v:g}"
    out = []
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else None
        if lo == -math.inf:
            out.append(f"< {fmt(hi)}{unit}")
        elif hi is None:
            out.append(f"≥ {fmt(lo)}{unit}")
        else:
            out.append(f"{fmt(lo)}–{fmt(hi)}{unit}")
    return out


def breakdown(ledger: pl.DataFrame) -> dict[str, list[dict]]:
    """Métricas de los trades ejecutados agrupadas por dimensión. Cada fila trae `key` (orden)
    y `label` (texto). Las dimensiones se conocen al entrar salvo exit_reason (resultado)."""
    t = ledger.filter(pl.col("status") == "taken")
    if t.is_empty():
        return {}
    et = pl.col("entry_time")
    tod = et.dt.time()
    t = t.with_columns(
        _weekday=et.dt.weekday(), _hour=et.dt.hour(), _month=et.dt.month(),
        _session=pl.when(tod < RTH_START).then(pl.lit("premarket"))
                   .when(tod < RTH_END).then(pl.lit("regular")).otherwise(pl.lit("after hours")),
    )
    out: dict[str, pl.DataFrame] = {
        "weekday": t.group_by(key="_weekday").agg(_metrics()).with_columns(
            label=pl.col("key").map_elements(lambda d: WEEKDAYS[d - 1], return_dtype=pl.Utf8)),
        "hour": t.group_by(key="_hour").agg(_metrics()).with_columns(
            label=pl.format("{}:00", pl.col("key").cast(pl.Utf8).str.zfill(2))),
        "month_of_year": t.group_by(key="_month").agg(_metrics()).with_columns(
            label=pl.col("key").map_elements(lambda m: MONTHS[m - 1], return_dtype=pl.Utf8)),
        "session": t.group_by(label="_session").agg(_metrics()).with_columns(
            key=pl.col("label").replace_strict({"premarket": 0, "regular": 1, "after hours": 2})),
        "exit_reason": t.group_by(label="exit_reason").agg(_metrics()).with_columns(
            key=pl.col("label").replace_strict({"stop_loss": 0, "take_profit": 1, "eod": 2}, default=3)),
    }
    for name, (col, edges, unit) in BUCKETS.items():
        labels = _bucket_label(edges, unit)
        idx = pl.lit(0)
        for i, lo in enumerate(edges[1:], start=1):
            idx = idx + (pl.col(col) >= lo).cast(pl.Int32)
        b = t.filter(pl.col(col).is_not_null()).with_columns(_b=idx)
        out[name] = b.group_by(key="_b").agg(_metrics()).with_columns(
            label=pl.col("key").map_elements(lambda i: labels[i], return_dtype=pl.Utf8))
    return {k: v.sort("key").to_dicts() for k, v in out.items()}


def top_tickers(ledger: pl.DataFrame, n: int = 15) -> dict[str, list[dict]]:
    """Tickers con más ganancia y más pérdida (concentración del resultado)."""
    t = ledger.filter(pl.col("status") == "taken")
    if t.is_empty():
        return {"best": [], "worst": []}
    g = t.group_by(label="ticker").agg(_metrics())
    return {"best": g.sort("net_pnl_usd", descending=True).head(n).to_dicts(),
            "worst": g.sort("net_pnl_usd").head(n).to_dicts()}


def concentration(ledger: pl.DataFrame) -> dict:
    """Qué parte del P&L neto aportan los mejores trades/días (dependencia de outliers)."""
    t = ledger.filter(pl.col("status") == "taken")
    total = float(t["net_pnl_usd"].sum()) if not t.is_empty() else 0.0
    if not total:
        return {}
    s = t["net_pnl_usd"].sort(descending=True)
    n = len(s)
    out = {"net_pnl_usd": total, "trades": n}
    for k in (1, 5, 10):
        top = max(1, round(n * k / 100))
        out[f"top{k}pct_trades_share_pct"] = float(s.head(top).sum()) / total * 100
    out["pnl_without_top10_trades_usd"] = total - float(s.head(10).sum())
    return out


def r_histogram(ledger: pl.DataFrame, width: float = 0.25, lo: float = -3.0, hi: float = 4.0) -> list[dict]:
    """Distribución de R (P&L / riesgo inicial). Los extremos se agrupan en el primer/último cubo."""
    r = ledger.filter(pl.col("status") == "taken")["r_multiple"].drop_nulls()
    if r.is_empty():
        return []
    n_bins = int(round((hi - lo) / width))
    idx = ((r.clip(lo, hi - 1e-9) - lo) / width).floor().cast(pl.Int64)
    counts = idx.value_counts().sort(idx.name)
    cnt = dict(zip(counts[idx.name].to_list(), counts["count"].to_list()))
    return [{"from": lo + i * width, "to": lo + (i + 1) * width, "count": int(cnt.get(i, 0)),
             "open_low": i == 0, "open_high": i == n_bins - 1} for i in range(n_bins)]


def return_histogram(daily: pl.DataFrame, init: float, bins: int = 40) -> list[dict]:
    """Distribución de retornos diarios (%) de los días con P&L (excluye días sin cierres)."""
    r = with_returns(daily, init).filter(pl.col("pnl_usd") != 0)["return_pct"]
    if r.is_empty():
        return []
    lo, hi = float(r.quantile(0.01)), float(r.quantile(0.99))
    if hi <= lo:
        hi = lo + 1
    w = (hi - lo) / bins
    idx = ((r.clip(lo, hi - 1e-12) - lo) / w).floor().cast(pl.Int64)
    vc = idx.value_counts()
    cnt = dict(zip(vc[idx.name].to_list(), vc["count"].to_list()))
    return [{"from": lo + i * w, "to": lo + (i + 1) * w, "count": int(cnt.get(i, 0))} for i in range(bins)]


# --------------------------------------------------------------------------- riesgo

def drawdown_periods(daily: pl.DataFrame, top: int = 10) -> list[dict]:
    """Los `top` peores drawdowns (sobre el equity diario): pico, valle, recuperación, profundidad
    y duración en días hábiles. recovery = null si todavía no se recuperó."""
    d = daily.sort("date")
    eq, dates = d["equity"].to_list(), d["date"].to_list()
    out, peak_i, valley_i, in_dd = [], 0, 0, False
    for i, v in enumerate(eq):
        if v >= eq[peak_i]:
            if in_dd:
                out.append((peak_i, valley_i, i))
                in_dd = False
            peak_i = valley_i = i
        else:
            in_dd = True
            if v < eq[valley_i]:
                valley_i = i
    if in_dd:
        out.append((peak_i, valley_i, None))
    rows = [{
        "peak": dates[p], "valley": dates[v], "recovery": dates[r] if r is not None else None,
        "depth_pct": (1 - eq[v] / eq[p]) * 100, "depth_usd": eq[p] - eq[v],
        "days_to_valley": v - p, "days_to_recover": (r - v) if r is not None else None,
        "days_total": (r if r is not None else len(eq) - 1) - p,
    } for p, v, r in out]
    return sorted(rows, key=lambda x: -x["depth_pct"])[:top]


def rolling(strategy_daily: pl.DataFrame, bench_daily: pl.DataFrame | None, init: float,
            window: int = 63) -> list[dict]:
    """Métricas móviles de `window` días hábiles: Sharpe y retorno de la estrategia y, si hay
    benchmark, correlación y beta de los retornos diarios contra él."""
    s = with_returns(strategy_daily, init).select("date", rs=pl.col("return_pct") / 100)
    if bench_daily is not None and not bench_daily.is_empty():
        b = with_returns(bench_daily.select("date", "equity"), init).select("date", rb=pl.col("return_pct") / 100)
        s = s.join(b, on="date", how="left")
    else:
        s = s.with_columns(rb=pl.lit(None, pl.Float64))
    rs, rb = pl.col("rs"), pl.col("rb")
    mean_s, std_s = rs.rolling_mean(window), rs.rolling_std(window)
    cov = (rs * rb).rolling_mean(window) - rs.rolling_mean(window) * rb.rolling_mean(window)
    var_b = (rb * rb).rolling_mean(window) - rb.rolling_mean(window) ** 2
    var_s = (rs * rs).rolling_mean(window) - rs.rolling_mean(window) ** 2
    r = s.with_columns(
        sharpe=pl.when(std_s > 0).then(mean_s / std_s * math.sqrt(252)),
        return_pct=((1 + rs).log().rolling_sum(window).exp() - 1) * 100,
        bench_return_pct=((1 + rb).log().rolling_sum(window).exp() - 1) * 100,
        correlation=pl.when((var_b > 0) & (var_s > 0)).then(cov / (var_b * var_s).sqrt()),
        beta=pl.when(var_b > 0).then(cov / var_b),
    ).slice(window - 1)
    return r.select("date", "sharpe", "return_pct", "bench_return_pct", "correlation", "beta").to_dicts()


def scatter(strategy_daily: pl.DataFrame, bench_daily: pl.DataFrame, init: float) -> list[dict]:
    """Pares (retorno diario benchmark, retorno diario estrategia) en %."""
    s = with_returns(strategy_daily, init).select("date", s=pl.col("return_pct"))
    b = with_returns(bench_daily.select("date", "equity"), init).select("date", b=pl.col("return_pct"))
    return s.join(b, on="date").sort("date").to_dicts()


def regime(strategy_daily: pl.DataFrame, bench_daily: pl.DataFrame, init: float) -> list[dict]:
    """Retorno de la estrategia según cómo fue el benchmark ese mes (sube / lateral / baja):
    ¿la estrategia depende del mercado?"""
    s = periodic(strategy_daily, init)["monthly"].select("year", "month", s=pl.col("return_pct"))
    b = periodic(bench_daily.select("date", "equity"), init)["monthly"].select("year", "month", b=pl.col("return_pct"))
    j = s.join(b, on=["year", "month"])
    if j.is_empty():
        return []
    j = j.with_columns(regime=pl.when(pl.col("b") > 2).then(pl.lit("sube > 2%"))
                       .when(pl.col("b") < -2).then(pl.lit("baja < −2%")).otherwise(pl.lit("lateral ±2%")))
    order = {"baja < −2%": 0, "lateral ±2%": 1, "sube > 2%": 2}
    g = j.group_by("regime").agg(months=pl.len(), avg_strategy_pct=pl.col("s").mean(),
                                 avg_benchmark_pct=pl.col("b").mean(),
                                 positive_pct=(pl.col("s") > 0).mean() * 100)
    return sorted(g.to_dicts(), key=lambda r: order[r["regime"]])


# --------------------------------------------------------------------------- cartera

def correlation_matrix(series: dict[str, pl.DataFrame], init: dict[str, float]) -> dict:
    """Correlación de retornos diarios entre equities [date, equity] (mismo calendario)."""
    names = list(series)
    j = None
    for n in names:
        r = with_returns(series[n].select("date", "equity"), init[n]).select("date", pl.col("return_pct").alias(n))
        j = r if j is None else j.join(r, on="date", how="inner")
    m = [[_f(j.select(pl.corr(a, b))[0, 0]) if a != b else 1.0 for b in names] for a in names] if j is not None else []
    return {"names": names, "matrix": m}


def portfolio_stats(daily: pl.DataFrame, init: float) -> dict:
    """Stats de riesgo/retorno de una curva diaria [date, equity] (cartera combinada)."""
    d = with_returns(daily, init)
    eq, r = d["equity"], d["return_pct"] / 100
    final = float(eq[-1]) if len(eq) else init
    years = max((d["date"][-1] - d["date"][0]).days, 1) / 365.25 if len(eq) else 1
    std = r.std() if len(r) > 1 else None
    down = math.sqrt((r.clip(upper_bound=0) ** 2).mean()) if len(r) else 0
    peak = eq.cum_max()
    dd = float((1 - eq / peak).max() or 0) * 100
    cagr = ((final / init) ** (1 / years) - 1) * 100 if final > 0 else -100.0
    months = periodic(daily, init)["monthly"]
    return {
        "initial_equity": init, "final_equity": final, "net_pnl_usd": final - init,
        "total_return_pct": (final / init - 1) * 100, "cagr_pct": cagr,
        "annual_volatility_pct": _f(std * math.sqrt(252) * 100) if std else None,
        "sharpe": _f(r.mean() / std * math.sqrt(252)) if std else None,
        "sortino": _f(r.mean() / down * math.sqrt(252)) if down else None,
        "max_drawdown_pct": dd, "max_drawdown_usd": float((peak - eq).max() or 0),
        "calmar": cagr / dd if dd else None,
        "positive_months_pct": _f((months["return_pct"] > 0).mean() * 100) if len(months) else None,
        "best_month_pct": _f(months["return_pct"].max()), "worst_month_pct": _f(months["return_pct"].min()),
    }
