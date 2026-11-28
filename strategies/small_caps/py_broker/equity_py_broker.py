"""Curva de equity a partir de los trades de 1 acción de las estrategias py_broker.

El backtest (backtest_py_broker / run_py_broker) opera SIEMPRE 1 acción. Este paso toma esos
trades y simula una cuenta con capital inicial, dimensionando cada trade por riesgo:

  - Riesgo por trade (`--risk-pct` % o `--risk-usd` $) sobre una base que depende de `--sizing`:
        compound  base = equity realizado en el momento de la entrada (interés compuesto)
        fixed     base = capital inicial (el riesgo en $ no cambia)
    acciones = floor(riesgo_$ / |stop - entrada|): si salta el stop se pierde ~el riesgo elegido
    (puede ser más: la salida es al open de la vela siguiente).
  - Cuenta cash (1x): el buying power es el cash libre; cada posición abierta (short) reserva
    acciones * entrada + la comisión de entrada. Solo se abre un trade si hay buying power; si no
    alcanza para todas las acciones, se abren las que alcanzan (`capped_by_bp`); si no alcanza
    para 1 acción, el trade se salta (`skip_reason`).
  - Eventos en orden cronológico; con la misma hora, primero las salidas (liberan cash) y luego
    las entradas (por ticker). Las posiciones de distintos tickers pueden solaparse.
  - Comisiones estándar (IBKR Pro fixed) en entrada y salida: 0.005 $/acción, mínimo 1 $,
    máximo 1% del valor de la orden. Configurables. No incluye tasas regulatorias (SEC/FINRA).
  - Acciones enteras, redondeo hacia abajo.

Stats completas de la estrategia (ver SECTIONS), todas desde el capital inicial:
  cuenta · señales y ejecución (saltadas por buying power, posiciones simultáneas, tamaño) ·
  rendimiento (equity final, P&L bruto/neto, comisiones, retorno, CAGR, volatilidad, mejor/peor
  día y mes, % meses positivos, retorno por año) · riesgo (max drawdown $/% con fechas, duración,
  ulcer index, Sharpe, Sortino, Calmar, recovery factor; diarios sobre los días hábiles) ·
  trades en $ (win rate, profit factor, payoff, expectancy, rachas, R múltiplos) · trades por
  acción (ret %, MAE/MFE, duración, % premarket, motivos de salida).
Con 1-3 corridas se imprimen completas por pantalla; siempre se guardan en summary.parquet.

Resultados:
    results/equity/<estr>/<params>/<tf>/<cuenta>/<periodo>_py_broker.parquet        trades con tamaño
    results/equity/<estr>/<params>/<tf>/<cuenta>/<periodo>_curve_py_broker.parquet  curva de equity
    results/equity/<estr>/<params>/<tf>/<cuenta>/<periodo>_py_broker.html           gráfico (--plot)
    results/equity/summary.parquet                                                  stats (upsert)
  <cuenta> = eq<capital>_<sizing>_risk<valor><pct|usd>; <periodo> = W01_IS_..., HOLDOUT o FULL
  (FULL = todos los periodos juntos sin duplicados).

Uso:
    python -m strategies.small_caps.py_broker.equity_py_broker --initial-equity 25000 --risk-pct 1
    python -m strategies.small_caps.py_broker.equity_py_broker --initial-equity 25000 --risk-usd 100 \\
        --sizing fixed --strategy vertical_spike_py_broker --params gap50_risk35_tp100 --period HOLDOUT --plot
"""

from __future__ import annotations

import argparse
import math
import re
import webbrowser
from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path

import polars as pl

from strategies.small_caps.engine import RTH_START
from strategies.small_caps.pipeline import DEFAULT_CONFIG, load_config, print_table, tradable_days, write
from strategies.small_caps.pipeline import RESULTS_DIR

SIZINGS = ("compound", "fixed")
EQUITY_DIR = RESULTS_DIR / "equity"
SUMMARY = EQUITY_DIR / "summary.parquet"
SUMMARY_KEY = ["strategy", "params", "timeframe", "account", "period"]
PERIOD_DATES = re.compile(r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})$")


@dataclass(frozen=True)
class Account:
    initial_equity: float
    sizing: str = "compound"              # compound | fixed
    risk_pct: float | None = 1.0          # % de la base por trade
    risk_usd: float | None = None         # o un monto fijo en $ (tiene prioridad)
    commission_per_share: float = 0.005
    commission_min: float = 1.0
    commission_max_pct: float = 1.0       # % del valor de la orden

    def __post_init__(self):
        if self.sizing not in SIZINGS:
            raise ValueError(f"sizing '{self.sizing}' no soportado: {', '.join(SIZINGS)}")
        if self.initial_equity <= 0:
            raise ValueError("initial_equity debe ser > 0")
        if self.risk_usd is None and (self.risk_pct is None or self.risk_pct <= 0):
            raise ValueError("indica risk_pct > 0 o risk_usd > 0")

    @property
    def tag(self) -> str:
        risk = f"{self.risk_usd:g}usd" if self.risk_usd is not None else f"{self.risk_pct:g}pct"
        return f"eq{self.initial_equity:g}_{self.sizing}_risk{risk}"

    def commission(self, shares: int, price: float) -> float:
        if shares <= 0:
            return 0.0
        c = max(self.commission_min, self.commission_per_share * shares)
        return min(c, self.commission_max_pct / 100 * shares * price)

    def risk_amount(self, equity: float) -> float:
        if self.risk_usd is not None:
            return self.risk_usd
        base = equity if self.sizing == "compound" else self.initial_equity
        return base * self.risk_pct / 100


LEDGER_SCHEMA = {
    "status": pl.Utf8,              # taken | skipped
    "skip_reason": pl.Utf8,         # no_buying_power | risk_below_one_share | null
    "shares": pl.Int64,
    "capped_by_bp": pl.Boolean,     # se abrieron menos acciones de las del riesgo por falta de cash
    "risk_usd": pl.Float64,         # riesgo objetivo del trade ($)
    "position_value": pl.Float64,   # acciones * entrada
    "commission_entry": pl.Float64,
    "commission_exit": pl.Float64,
    "gross_pnl_usd": pl.Float64,    # return (por acción) * acciones
    "net_pnl_usd": pl.Float64,      # menos comisiones
    "r_multiple": pl.Float64,       # net_pnl / (acciones * |stop - entrada|)
    "equity_at_entry": pl.Float64,  # equity realizado al entrar
    "cash_at_entry": pl.Float64,    # buying power libre al entrar (antes de abrir)
    "equity_after_exit": pl.Float64,
    "open_positions_at_entry": pl.Int64,  # posiciones abiertas (otros tickers) al entrar
}


def simulate(trades: pl.DataFrame, acct: Account) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Devuelve (trades con tamaño y P&L en $, curva de equity realizado por salida)."""
    t = trades.sort("entry_time", "ticker").with_row_index("_i")
    rows = t.to_dicts()
    # salida antes que entrada a la misma hora (libera cash), salvo la del propio trade (kind 2)
    events = sorted([(r["exit_time"], 0 if r["exit_time"] > r["entry_time"] else 2, r["ticker"], r["_i"])
                     for r in rows] +
                    [(r["entry_time"], 1, r["ticker"], r["_i"]) for r in rows])
    equity = cash = acct.initial_equity   # equity realizado / cash libre (sin lo reservado)
    open_now = 0
    out = {r["_i"]: {"status": "skipped", "skip_reason": None, "shares": 0, "capped_by_bp": False,
                     "commission_entry": 0.0, "commission_exit": 0.0, "gross_pnl_usd": 0.0,
                     "net_pnl_usd": 0.0} for r in rows}
    curve = [(t["entry_time"].min(), acct.initial_equity, None, None)] if rows else []
    for ts, kind, _, i in events:
        r, o = rows[i], out[i]
        price, stop = r["entry_price"], r["stop_loss_price"]
        if kind == 1:  # entrada
            risk_usd = acct.risk_amount(equity)
            per_share = abs(stop - price)
            want = math.floor(risk_usd / per_share) if per_share > 0 else 0
            o.update(risk_usd=risk_usd, equity_at_entry=equity, cash_at_entry=cash,
                     open_positions_at_entry=open_now)
            if want < 1:
                o["skip_reason"] = "risk_below_one_share"
                continue
            shares = min(want, math.floor(max(cash, 0) / price))
            while shares > 0 and shares * price + acct.commission(shares, price) > cash:
                shares -= 1
            if shares < 1:
                o["skip_reason"] = "no_buying_power"
                continue
            fee = acct.commission(shares, price)
            cash -= shares * price + fee
            open_now += 1
            o.update(status="taken", shares=shares, capped_by_bp=shares < want,
                     position_value=shares * price, commission_entry=fee)
        elif o["status"] == "taken":  # salida de un trade abierto
            shares = o["shares"]
            fee = acct.commission(shares, r["exit_price"])
            gross = r["return"] * shares
            net = gross - o["commission_entry"] - fee
            cash += shares * price + gross - fee   # libera la reserva + P&L - comisión de salida
            equity += net
            open_now -= 1
            o.update(commission_exit=fee, gross_pnl_usd=gross, net_pnl_usd=net,
                     r_multiple=net / (shares * abs(stop - price)) if stop != price else None,
                     equity_after_exit=equity)
            curve.append((ts, equity, r["ticker"], net))
    ledger = t.drop("_i").hstack(pl.DataFrame([out[r["_i"]] for r in rows], schema=LEDGER_SCHEMA))
    curve_df = pl.DataFrame(curve, schema={"time": t.schema["exit_time"], "equity": pl.Float64,
                                           "ticker": pl.Utf8, "net_pnl_usd": pl.Float64}, orient="row")
    return ledger, curve_df


def _streaks(values: list[float]) -> tuple[int, int]:
    """(máx. ganadores seguidos, máx. perdedores seguidos)."""
    w = l = bw = bl = 0
    for v in values:
        w, l = (w + 1, 0) if v > 0 else (0, l + 1) if v < 0 else (0, 0)
        bw, bl = max(bw, w), max(bl, l)
    return bw, bl


def _f(x) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


# secciones para imprimir las stats (las columnas de summary.parquet son las mismas)
SECTIONS = {
    "Cuenta": ["initial_equity", "sizing", "risk_pct", "risk_usd", "start", "end", "years", "trading_days"],
    "Señales y ejecución": ["signals", "trades", "skipped_no_bp", "skipped_risk", "capped_by_bp",
                            "days_with_trades", "pct_days_traded", "trades_per_day",
                            "max_open_positions", "avg_shares", "avg_position_value", "max_position_value",
                            "avg_risk_usd"],
    "Rendimiento": ["final_equity", "net_pnl_usd", "gross_pnl_usd", "commissions_usd",
                    "commissions_pct_of_gross", "total_return_pct", "cagr_pct", "annual_volatility_pct",
                    "best_day_pct", "worst_day_pct", "best_month_pct", "worst_month_pct",
                    "positive_months_pct", "yearly_return_pct"],
    "Riesgo": ["max_drawdown_usd", "max_drawdown_pct", "max_drawdown_peak", "max_drawdown_trough",
               "longest_drawdown_days", "ulcer_index", "sharpe", "sortino", "calmar", "recovery_factor"],
    "Trades ($)": ["win_rate", "profit_factor", "payoff_ratio", "expectancy_usd", "avg_win_usd",
                   "avg_loss_usd", "largest_win_usd", "largest_loss_usd", "max_consecutive_wins",
                   "max_consecutive_losses", "avg_r", "median_r", "total_r"],
    "Trades (por acción, %)": ["avg_ret_prct", "median_ret_prct", "sum_ret_prct", "profit_factor_pct",
                               "avg_MAE", "max_MAE", "avg_MFE", "max_MFE", "avg_hold_minutes",
                               "median_hold_minutes", "pct_entries_premarket", "exits_stop_loss",
                               "exits_take_profit", "exits_eod", "pct_stop_loss"],
}


def daily_equity(curve: pl.DataFrame, init: float, start: Date, end: Date,
                 days: list[Date]) -> pl.DataFrame:
    """Equity realizado al cierre de cada día hábil de [start, end] (día sin trades = anterior)."""
    return (pl.DataFrame({"date": [d for d in days if start <= d <= end]}, schema={"date": pl.Date})
            .join(curve.drop_nulls("ticker").with_columns(date=pl.col("time").dt.date())
                  .group_by("date").agg(pl.col("equity").last()), on="date", how="left")
            .sort("date").with_columns(pl.col("equity").forward_fill().fill_null(init)))


def stats(ledger: pl.DataFrame, curve: pl.DataFrame, acct: Account, start: Date, end: Date,
          days: list[Date]) -> dict:
    """Todas las stats de la estrategia con la cuenta simulada (en $ desde el capital inicial) y
    las de comportamiento de los trades ejecutados (% por acción, MAE/MFE, duración, salidas)."""
    init = acct.initial_equity
    taken = ledger.filter(pl.col("status") == "taken")
    n = len(taken)
    pnl = taken["net_pnl_usd"]
    wins, losses = pnl.filter(pnl > 0), pnl.filter(pnl < 0)
    final = float(curve["equity"][-1]) if not curve.is_empty() else init
    years = max((end - start).days, 1) / 365.25
    cagr = ((final / init) ** (1 / years) - 1) * 100 if final > 0 else -100.0

    # drawdown sobre la curva trade a trade (equity realizado tras cada salida)
    dd_usd = dd_pct = 0.0
    dd_peak = dd_trough = None
    if not curve.is_empty():
        c = curve.with_columns(peak=pl.col("equity").cum_max()).with_columns(
            dd=pl.col("peak") - pl.col("equity"), ddp=1 - pl.col("equity") / pl.col("peak"))
        k = int(c["ddp"].arg_max())
        dd_usd, dd_pct = float(c["dd"].max()), float(c["ddp"][k]) * 100
        if dd_pct > 0:
            dd_trough = c["time"][k]
            dd_peak = c.head(k + 1).filter(pl.col("equity") == c["peak"][k])["time"][-1]

    # equity al cierre de cada día hábil del periodo (día sin trades = igual al anterior)
    daily = daily_equity(curve, init, start, end, days)
    eqd = daily["equity"]
    rets = (eqd / eqd.shift(1, fill_value=init) - 1) if len(eqd) else pl.Series([], dtype=pl.Float64)
    std = rets.std() if len(rets) > 1 else None
    downside = math.sqrt((rets.clip(upper_bound=0) ** 2).mean()) if len(rets) else 0.0
    sharpe = float(rets.mean() / std * math.sqrt(252)) if std else None
    sortino = float(rets.mean() / downside * math.sqrt(252)) if downside else None
    under = (eqd < eqd.cum_max()).to_list() if len(eqd) else []
    longest = run = 0
    for u in under:
        run = run + 1 if u else 0
        longest = max(longest, run)
    ulcer = math.sqrt((((1 - eqd / eqd.cum_max()) * 100) ** 2).mean()) if len(eqd) else None

    def period_returns(fmt: str) -> pl.DataFrame:
        g = daily.group_by(pl.col("date").dt.strftime(fmt).alias("p")).agg(pl.col("equity").last()).sort("p")
        return g.with_columns(ret=(pl.col("equity") / pl.col("equity").shift(1, fill_value=init) - 1) * 100)

    months, yrs = period_returns("%Y-%m"), period_returns("%Y")
    hold = ((taken["exit_time"] - taken["entry_time"]).dt.total_seconds() / 60) if n else pl.Series([])
    r = taken["ret_prct"]
    r_loss = -r.filter(r < 0).sum()
    reasons = dict(taken.group_by("exit_reason").len().iter_rows()) if n else {}
    premarket = taken["entry_time"].dt.time() < RTH_START
    best_w, best_l = _streaks(pnl.to_list())
    gross = float(taken["gross_pnl_usd"].sum())
    comm = float((taken["commission_entry"] + taken["commission_exit"]).sum())
    avg_win, avg_loss = _f(wins.mean()), _f(losses.mean())
    trading_days = len(daily)
    days_traded = taken["date"].n_unique() if n else 0
    return {
        # cuenta
        "initial_equity": init, "sizing": acct.sizing, "risk_pct": acct.risk_pct, "risk_usd": acct.risk_usd,
        "start": start, "end": end, "years": years, "trading_days": trading_days,
        # señales y ejecución
        "signals": len(ledger), "trades": n,
        "skipped_no_bp": int((ledger["skip_reason"] == "no_buying_power").sum()),
        "skipped_risk": int((ledger["skip_reason"] == "risk_below_one_share").sum()),
        "capped_by_bp": int(taken["capped_by_bp"].sum()),
        "days_with_trades": days_traded,
        "pct_days_traded": days_traded / trading_days * 100 if trading_days else None,
        "trades_per_day": n / trading_days if trading_days else None,
        "max_open_positions": int(taken["open_positions_at_entry"].max() or 0) if n else 0,
        "avg_shares": _f(taken["shares"].mean()), "avg_position_value": _f(taken["position_value"].mean()),
        "max_position_value": _f(taken["position_value"].max()), "avg_risk_usd": _f(taken["risk_usd"].mean()),
        # rendimiento
        "final_equity": final, "net_pnl_usd": final - init, "gross_pnl_usd": gross, "commissions_usd": comm,
        "commissions_pct_of_gross": comm / abs(gross) * 100 if gross else None,
        "total_return_pct": (final / init - 1) * 100, "cagr_pct": cagr,
        "annual_volatility_pct": float(std * math.sqrt(252) * 100) if std else None,
        "best_day_pct": _f(rets.max() * 100) if len(rets) else None,
        "worst_day_pct": _f(rets.min() * 100) if len(rets) else None,
        "best_month_pct": _f(months["ret"].max()), "worst_month_pct": _f(months["ret"].min()),
        "positive_months_pct": _f((months["ret"] > 0).mean() * 100) if len(months) else None,
        "yearly_return_pct": " ".join(f"{p}:{v:+.1f}%" for p, v in yrs.select("p", "ret").iter_rows()),
        # riesgo
        "max_drawdown_usd": dd_usd, "max_drawdown_pct": dd_pct,
        "max_drawdown_peak": dd_peak, "max_drawdown_trough": dd_trough,
        "longest_drawdown_days": longest, "ulcer_index": ulcer, "sharpe": sharpe, "sortino": sortino,
        "calmar": cagr / dd_pct if dd_pct else None,
        "recovery_factor": (final - init) / dd_usd if dd_usd else None,
        # trades en $
        "win_rate": _f((pnl > 0).mean() * 100) if n else None,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) else None,
        "payoff_ratio": avg_win / -avg_loss if avg_win and avg_loss else None,
        "expectancy_usd": _f(pnl.mean()), "avg_win_usd": avg_win, "avg_loss_usd": avg_loss,
        "largest_win_usd": _f(pnl.max()) if n else None, "largest_loss_usd": _f(pnl.min()) if n else None,
        "max_consecutive_wins": best_w, "max_consecutive_losses": best_l,
        "avg_r": _f(taken["r_multiple"].mean()), "median_r": _f(taken["r_multiple"].median()),
        "total_r": _f(taken["r_multiple"].sum()) if n else None,
        # comportamiento por acción (como el summary del backtest, solo trades ejecutados)
        "avg_ret_prct": _f(r.mean()), "median_ret_prct": _f(r.median()), "sum_ret_prct": _f(r.sum()) if n else None,
        "profit_factor_pct": float(r.filter(r > 0).sum() / r_loss) if r_loss > 0 else None,
        "avg_MAE": _f(taken["MAE"].mean()), "max_MAE": _f(taken["MAE"].max()),
        "avg_MFE": _f(taken["MFE"].mean()), "max_MFE": _f(taken["MFE"].max()),
        "avg_hold_minutes": _f(hold.mean()), "median_hold_minutes": _f(hold.median()),
        "pct_entries_premarket": _f(premarket.mean() * 100) if n else None,
        "exits_stop_loss": reasons.get("stop_loss", 0), "exits_take_profit": reasons.get("take_profit", 0),
        "exits_eod": reasons.get("eod", 0),
        "pct_stop_loss": reasons.get("stop_loss", 0) / n * 100 if n else None,
    }


def print_stats(row: dict) -> None:
    """Stats de una corrida en vertical, por secciones."""
    print(f"\n== {row['strategy']} {row['params']} [{row['timeframe']}] · {row['account']} · {row['period']}")
    for title, keys in SECTIONS.items():
        print(f"  {title}")
        for k in keys:
            v = row.get(k)
            txt = f"{v:,.2f}" if isinstance(v, float) else "—" if v is None else str(v)
            print(f"    {k:28s} {txt}")


def load_periods(folder: Path, stops: str) -> dict[str, pl.DataFrame]:
    """{periodo: trades} de un directorio de backtest py_broker, más FULL (todo sin duplicados)."""
    from strategies.results import split_trade_name
    out = {}
    for f in sorted(folder.glob("*_py_broker.parquet")):
        period, s = split_trade_name(f.name)
        if s == stops:
            out[period] = pl.read_parquet(f)
    if out:
        out["FULL"] = pl.concat(list(out.values()), how="diagonal_relaxed").unique(
            ["ticker", "entry_time"], keep="first")
    return out


def period_bounds(name: str, trades: pl.DataFrame, days: list[Date]) -> tuple[Date, Date]:
    m = PERIOD_DATES.search(name)
    if m:
        return Date.fromisoformat(m[1]), Date.fromisoformat(m[2])
    if name == "HOLDOUT" and not trades.is_empty():
        return trades["date"].min(), days[-1]
    if trades.is_empty():
        return days[0], days[-1]
    return trades["date"].min(), trades["date"].max()


def upsert(rows: list[dict], path: Path = SUMMARY) -> Path:
    """Stats de equity acumuladas; cada familia tiene su summary (results/equity/summary.parquet)."""
    new = pl.DataFrame(rows, infer_schema_length=None)
    if path.exists():
        old = pl.read_parquet(path)
        new = pl.concat([old.join(new.select(SUMMARY_KEY), on=SUMMARY_KEY, how="anti"), new],
                        how="diagonal_relaxed")
    return write(new.sort(SUMMARY_KEY), path)


def plot_curve(curve: pl.DataFrame, title: str, path: Path) -> Path:
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    eq = curve["equity"]
    dd = (eq / eq.cum_max() - 1) * 100
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.04)
    fig.add_trace(go.Scatter(x=curve["time"].to_list(), y=eq.to_list(), mode="lines", name="equity",
                             customdata=list(zip(curve["ticker"].to_list(), curve["net_pnl_usd"].to_list())),
                             hovertemplate="%{x}<br>equity $%{y:,.2f}<br>%{customdata[0]} "
                                           "%{customdata[1]:+,.2f}<extra></extra>"), row=1, col=1)
    fig.add_trace(go.Scatter(x=curve["time"].to_list(), y=dd.to_list(), mode="lines", fill="tozeroy",
                             name="drawdown %", line={"color": "#d62728"}), row=2, col=1)
    fig.update_layout(title=title, height=750, showlegend=False, hovermode="x unified")
    fig.update_yaxes(title_text="equity ($)", row=1, col=1)
    fig.update_yaxes(title_text="drawdown (%)", row=2, col=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(path, include_plotlyjs=True)
    return path


def main():
    from strategies.small_caps.py_broker.registry_py_broker import PY_BROKER_STRATEGIES, pairs

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--initial-equity", type=float, required=True)
    risk = ap.add_mutually_exclusive_group(required=True)
    risk.add_argument("--risk-pct", type=float, help="riesgo por trade, %% de la base (ver --sizing)")
    risk.add_argument("--risk-usd", type=float, help="riesgo por trade, $ fijos")
    ap.add_argument("--sizing", choices=SIZINGS, default="compound")
    ap.add_argument("--commission-per-share", type=float, default=0.005)
    ap.add_argument("--commission-min", type=float, default=1.0)
    ap.add_argument("--commission-max-pct", type=float, default=1.0)
    # estrategias fuera del config de small caps (p. ej. orb_py_broker): sus combinaciones se
    # descubren en las carpetas de results/backtest/<estrategia>/<params>/<tf>/
    from strategies.results import find_strategy, results_dir, strategy_dirs
    others = sorted(d.name for _, d in strategy_dirs() if d.name not in PY_BROKER_STRATEGIES)
    ap.add_argument("--strategy", nargs="+", choices=sorted(PY_BROKER_STRATEGIES) + others, metavar="NOMBRE")
    ap.add_argument("--params", nargs="+", metavar="TAG", help="p. ej. gap50_risk35_tp100")
    ap.add_argument("--period", nargs="+", metavar="NOMBRE",
                    help="W01_IS_..., W01_OOS_..., HOLDOUT, FULL (o un prefijo como W01_OOS); defecto: todos")
    ap.add_argument("--timeframe")
    ap.add_argument("--stops", choices=("touch", "intrabar"), default="touch")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--plot", action="store_true", help="gráfico HTML de la curva de equity por periodo")
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()

    acct = Account(args.initial_equity, args.sizing, args.risk_pct, args.risk_usd,
                   args.commission_per_share, args.commission_min, args.commission_max_pct)
    chosen = args.strategy or sorted(PY_BROKER_STRATEGIES) + others
    specs = [PY_BROKER_STRATEGIES[n] for n in chosen if n in PY_BROKER_STRATEGIES]
    targets: list[tuple[str, str, str]] = []  # (estrategia, params, timeframe)
    if specs:
        _, combos = load_config(args.config, args.timeframe, [s.base for s in specs])
        targets += [(s.name, c.tag, c.timeframe) for s, c in pairs(specs, combos)]
    for n in chosen:
        if n not in PY_BROKER_STRATEGIES:
            targets += [(n, tf.parent.name, tf.name)
                        for tf in sorted(find_strategy(n)[1].glob("*/*")) if tf.is_dir()
                        and (not args.timeframe or tf.name == args.timeframe)]
    targets = [t for t in targets if not args.params or t[1] in args.params]
    days = tradable_days()
    account = acct.tag + ("_intrabar" if args.stops == "intrabar" else "")
    print(f"Equity · cuenta {account} · comisiones {acct.commission_per_share}$/acción "
          f"(mín {acct.commission_min}$, máx {acct.commission_max_pct}%)\n")

    rows, plots = [], []
    rows_by_family: dict[str, list[dict]] = {}
    for name, tag, tf in targets:
        found = find_strategy(name)
        family = found[0] if found else "small_caps"
        src = results_dir(family) / "backtest" / name / tag / tf
        periods = load_periods(src, args.stops)
        if not periods:
            print(f"{name} {tag} [{tf}]: sin trades en {src} (corre antes el backtest)")
            continue
        for p, trades in periods.items():
            if args.period and not any(p == x or p.startswith(x) for x in args.period):
                continue
            ledger, curve = simulate(trades, acct)
            start, end = period_bounds(p, trades, days)
            out_dir = results_dir(family) / "equity" / name / tag / tf / account
            write(ledger, out_dir / f"{p}_py_broker.parquet")
            write(curve, out_dir / f"{p}_curve_py_broker.parquet")
            st = stats(ledger, curve, acct, start, end, days)
            row = {"strategy": name, "params": tag, "timeframe": tf, "account": account, "period": p, **st}
            rows.append(row)
            rows_by_family.setdefault(family, []).append(row)
            if args.plot and not curve.is_empty():
                plots.append(plot_curve(curve, f"{name} {tag} [{tf}] · {account} · {p}",
                                        out_dir / f"{p}_py_broker.html"))
    if not rows:
        return
    for family, fam_rows in rows_by_family.items():
        print(f"Stats guardadas en {upsert(fam_rows, results_dir(family) / 'equity' / 'summary.parquet')}")
    print()
    if len(rows) <= 3:
        for r in rows:
            print_stats(r)
    else:
        print_table(pl.DataFrame(rows, infer_schema_length=None).select(
            "strategy", "params", "period", "trades", "skipped_no_bp", "final_equity", "total_return_pct",
            "cagr_pct", "max_drawdown_pct", "sharpe", "sortino", "win_rate", "profit_factor", "avg_r"))
        print("  (todas las stats en summary.parquet; con un solo periodo/estrategia se imprimen completas)")
    for p in plots:
        print(f"Gráfico: {p}")
    if plots and not args.no_open and len(plots) <= 3:
        for p in plots:
            webbrowser.open(p.as_uri())


if __name__ == "__main__":
    main()
