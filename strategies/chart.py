"""Gráfico de velas de un ticker en una fecha y timeframe, con el día anterior, en el navegador.

Muestra el día pedido y, por defecto, 1 día de mercado anterior (--prev), con todas las horas
del fichero (premarket 04:00-09:30 y after hours 16:00-20:00 sombreados). Se ocultan las noches,
los fines de semana y los festivos. Línea del cierre previo (16:00) del día pedido.

Las velas se construyen siempre desde el fichero de 1 minuto, así vale cualquier timeframe en
minutos u horas: 1min, 2min, 3min, 5min, 10min, 15min, 30min, 1h, 2h, 4h...

HTML en charts/<TICKER>_<FECHA>_<TF>.html (se abre en el navegador).

Uso (desde la raíz del proyecto):
    python -m strategies.chart --ticker JAGX --date 2026-11-24 --timeframe 5min
    python -m strategies.chart --ticker TQQQ --date 2026-11-24 --timeframe 1min --prev 0
    python -m strategies.chart --ticker JAGX --date 2026-11-24 --no-open
"""

from __future__ import annotations

import argparse
import re
import sys
import webbrowser
from datetime import date as Date, datetime, time, timedelta
from pathlib import Path

import plotly.graph_objects as go
import polars as pl
from plotly.subplots import make_subplots

from strategies.small_caps.daily_stats import trading_calendar
from strategies.small_caps.engine import RTH_END, RTH_START, day_file

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "charts"
EXT_END = time(20, 0)
UP, DOWN = "#26a69a", "#ef5350"
BG = "#111111"  # fondo oscuro (el de plotly_dark)


def parse_timeframe(tf: str) -> tuple[str, timedelta]:
    """'5min' -> ('5m', 5 min); '1h' -> ('1h', 1 h)."""
    m = re.fullmatch(r"(\d+)(min|h)", tf)
    if not m or int(m[1]) < 1:
        raise argparse.ArgumentTypeError(f"timeframe no válido: {tf!r} (p. ej. 1min, 5min, 15min, 1h)")
    n, unit = int(m[1]), m[2]
    return (f"{n}m", timedelta(minutes=n)) if unit == "min" else (f"{n}h", timedelta(hours=n))


def load_bars(ticker: str, days: list[Date], every: str) -> pl.DataFrame:
    files = [day_file(d) for d in days]
    bars = (pl.scan_parquet(files)
            .filter(pl.col("ticker") == ticker)
            .select("window_start", "open", "high", "low", "close", "volume")
            .collect()
            .sort("window_start"))
    if every == "1m" or bars.is_empty():
        return bars
    return (bars.group_by(pl.col("window_start").dt.truncate(every))
            .agg(pl.col("open").first(), pl.col("high").max(), pl.col("low").min(),
                 pl.col("close").last(), pl.col("volume").sum())
            .sort("window_start"))


def rth_close(bars: pl.DataFrame, d: Date) -> float | None:
    """Cierre de la sesión regular de `d` (última vela de 1 minuto antes de 16:00)."""
    rth = bars.filter((pl.col("window_start").dt.date() == d) & (pl.col("window_start").dt.time() < RTH_END))
    return float(rth["close"][-1]) if not rth.is_empty() else None


def make_figure(ticker: str, day: Date | None, timeframe: str, prev: int = 1):
    """Figura de velas + volumen de `ticker` (día pedido + `prev` días anteriores).
    Devuelve (fig, day, shown, n_velas); sale con un mensaje si no hay datos."""
    every, _ = parse_timeframe(timeframe)
    cal = trading_calendar()
    day = day or cal[-1]
    if day not in cal:
        sys.exit(f"{day}: no hay fichero de 1 minuto descargado (día sin mercado o sin descargar)")
    i = cal.index(day)
    days = cal[max(0, i - prev): i + 1]
    prev_day = cal[i - 1] if i > 0 else None

    minute = load_bars(ticker, ([prev_day] if prev_day and prev_day not in days else []) + days, "1m")
    if minute.filter(pl.col("window_start").dt.date() == day).is_empty():
        sys.exit(f"{ticker}: sin velas el {day}")
    pdc = rth_close(minute, prev_day) if prev_day else None
    bars = load_bars(ticker, days, every)

    x = bars["window_start"].dt.replace_time_zone(None).to_list()
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.8, 0.2], vertical_spacing=0.03)
    fig.add_trace(go.Candlestick(x=x, open=bars["open"], high=bars["high"], low=bars["low"], close=bars["close"],
                                 increasing_line_color=UP, decreasing_line_color=DOWN, name=ticker,
                                 showlegend=False), row=1, col=1)
    colors = [UP if c >= o else DOWN for o, c in zip(bars["open"], bars["close"])]
    fig.add_trace(go.Bar(x=x, y=bars["volume"], marker_color=colors, opacity=0.6, name="volumen",
                         showlegend=False), row=2, col=1)

    for d in days:
        at = lambda t: datetime.combine(d, t)  # noqa: E731
        for x0, x1, label in ((at(time(4, 0)), at(RTH_START), "premarket"), (at(RTH_END), at(EXT_END), "after hours")):
            fig.add_vrect(x0=x0, x1=x1, fillcolor="#9aa5b1", opacity=0.10, line_width=0,
                          annotation_text=label if d == day else None, annotation_position="top left")
        if d != days[0]:
            fig.add_vline(x=at(time(4, 0)), line=dict(color="#777", width=1, dash="dot"))
    if pdc is not None:
        fig.add_hline(y=pdc, line=dict(color="#bbbbbb", dash="dot", width=1), row=1, col=1,
                      annotation_text=f"cierre previo {pdc:.4g}", annotation_position="bottom right")

    # noches, fines de semana y festivos fuera del eje
    missing = [str(d) for d in (days[0] + timedelta(n) for n in range((day - days[0]).days))
               if d.weekday() < 5 and d not in cal]
    fig.update_xaxes(rangebreaks=[dict(bounds=[20, 4], pattern="hour"), dict(bounds=["sat", "mon"]),
                                  *([dict(values=missing)] if missing else [])],
                     showspikes=True, spikemode="across", spikethickness=1)
    fig.update_yaxes(showspikes=True, spikethickness=1, row=1, col=1)

    today = minute.filter(pl.col("window_start").dt.date() == day)
    rth = today.filter(pl.col("window_start").dt.time().is_between(RTH_START, RTH_END, closed="left"))
    info = [f"H {today['high'].max():.4g}", f"L {today['low'].min():.4g}"]
    if pdc:
        pm = today.filter(pl.col("window_start").dt.time() < RTH_START)
        if not pm.is_empty():
            info.append(f"gap premarket {(pm['close'][-1] / pdc - 1) * 100:+.1f}%")
        if not rth.is_empty():
            info.append(f"open {rth['open'][0]:.4g} ({(rth['open'][0] / pdc - 1) * 100:+.1f}%)")
            info.append(f"cierre {rth['close'][-1]:.4g} ({(rth['close'][-1] / pdc - 1) * 100:+.1f}%)")
    shown = f"{days[0]} → {day}" if len(days) > 1 else str(day)
    fig.update_layout(title=f"{ticker} · {timeframe} · {shown}<br><sup>{day}: {' · '.join(info)}</sup>",
                      xaxis_rangeslider_visible=False, hovermode="x unified", template="plotly_dark",
                      paper_bgcolor=BG, plot_bgcolor=BG, margin=dict(l=60, r=40, t=80, b=40), dragmode="pan",
                      legend=dict(orientation="h", y=1.02, x=1, xanchor="right", yanchor="bottom"))
    return fig, day, shown, bars.height


def save_figure(fig, path: Path, open_browser: bool = True) -> Path:
    """HTML autocontenido con fondo oscuro; lo abre en una pestaña del navegador."""
    path.parent.mkdir(parents=True, exist_ok=True)
    html = fig.to_html(include_plotlyjs=True, config={"scrollZoom": True}, default_height="100vh")
    path.write_text(html.replace("<head>", f"<head><style>html,body{{margin:0;background:{BG}}}</style>", 1))
    if open_browser:
        webbrowser.open_new_tab(path.resolve().as_uri())
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--date", type=Date.fromisoformat, help="por defecto, el último día descargado")
    ap.add_argument("--timeframe", default="15min", help="1min, 5min, 15min (defecto), 1h...")
    ap.add_argument("--prev", type=int, default=1, help="días de mercado anteriores a mostrar (defecto 1)")
    ap.add_argument("--no-open", action="store_true", help="solo guarda el HTML, sin abrir el navegador")
    args = ap.parse_args()

    ticker = args.ticker.upper()
    try:
        parse_timeframe(args.timeframe)
    except argparse.ArgumentTypeError as e:
        ap.error(str(e))
    if args.prev < 0:
        ap.error("--prev debe ser >= 0")
    fig, day, shown, n = make_figure(ticker, args.date, args.timeframe, args.prev)
    path = save_figure(fig, OUT_DIR / f"{ticker}_{day}_{args.timeframe}.html", not args.no_open)
    print(f"{ticker} {args.timeframe} {shown}: {n} velas → {path}")


if __name__ == "__main__":
    main()
