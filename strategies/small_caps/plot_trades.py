"""Gráfico de velas de un ticker-día con sus trades (HTML interactivo de plotly).

Por trade: marca de entrada, línea de stop loss (desde la entrada hasta la salida), línea de
take profit si lo hay, y marca de salida (verde si gana, roja si pierde). Además, la línea del
umbral de gap y el premarket sombreado.
"""

from __future__ import annotations

import webbrowser
from datetime import time
from pathlib import Path

import plotly.graph_objects as go
import polars as pl
from plotly.subplots import make_subplots

from strategies.small_caps.engine import RTH_START

ENTRY_COLOR = "#1f77b4"
STOP_COLOR = "#d62728"
TARGET_COLOR = "#2ca02c"


def _naive(s: pl.Series) -> list:
    """Hora de Nueva York sin zona horaria (plotly muestra la hora tal cual)."""
    return s.dt.replace_time_zone(None).to_list()


def plot_trades(bars: pl.DataFrame, trades: pl.DataFrame, title: str, path: Path,
                gap_price: float | None = None, open_browser: bool = True) -> Path:
    bars = bars.sort("window_start")
    x = _naive(bars["window_start"])
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.8, 0.2],
                        vertical_spacing=0.03)
    fig.add_trace(go.Candlestick(x=x, open=bars["open"], high=bars["high"], low=bars["low"],
                                 close=bars["close"], name="velas", showlegend=False), row=1, col=1)
    fig.add_trace(go.Bar(x=x, y=bars["volume"], name="volumen", marker_color="#9aa5b1",
                         showlegend=False), row=2, col=1)

    pre = bars.filter(pl.col("window_start").dt.time() < RTH_START)
    if not pre.is_empty():
        fig.add_vrect(x0=x[0], x1=_naive(pre["window_end"])[-1], fillcolor="#888", opacity=0.08,
                      line_width=0, annotation_text="premarket", annotation_position="top left")
    if gap_price is not None:
        fig.add_hline(y=gap_price, line=dict(color="#7f7f7f", dash="dot", width=1),
                      annotation_text=f"umbral gap {gap_price:.4g}", annotation_position="bottom right",
                      row=1, col=1)

    for k, t in enumerate(trades.sort("entry_time").iter_rows(named=True), start=1):
        entry_t = t["entry_time"].replace(tzinfo=None)
        exit_t = t["exit_time"].replace(tzinfo=None)
        short = t["side"] == "short"
        group = f"trade{k}"
        fig.add_trace(go.Scatter(
            x=[entry_t, exit_t], y=[t["stop_loss_price"]] * 2, mode="lines", legendgroup=group,
            name=f"#{k} stop loss {t['stop_loss_price']:.4g}",
            line=dict(color=STOP_COLOR, dash="dash", width=2)), row=1, col=1)
        if t["take_profit_price"] is not None:
            fig.add_trace(go.Scatter(
                x=[entry_t, exit_t], y=[t["take_profit_price"]] * 2, mode="lines", legendgroup=group,
                name=f"#{k} take profit {t['take_profit_price']:.4g}",
                line=dict(color=TARGET_COLOR, dash="dash", width=2)), row=1, col=1)
        fig.add_trace(go.Scatter(
            x=[entry_t], y=[t["entry_price"]], mode="markers+text", legendgroup=group,
            name=f"#{k} entry {t['side']} {t['entry_price']:.4g}", text=[f"#{k}"],
            textposition="top center",
            marker=dict(symbol="triangle-down" if short else "triangle-up", size=16,
                        color=ENTRY_COLOR, line=dict(color="black", width=1)),
            hovertext=[f"entry {t['side']} @ {t['entry_price']:.4f}<br>{entry_t:%H:%M}"],
            hoverinfo="text"), row=1, col=1)
        win = (t["ret_prct"] or 0) > 0
        fig.add_trace(go.Scatter(
            x=[exit_t], y=[t["exit_price"]], mode="markers", legendgroup=group,
            name=f"#{k} exit {t['exit_reason']} {t['ret_prct']:+.2f}%",
            marker=dict(symbol="x", size=14, color=TARGET_COLOR if win else STOP_COLOR,
                        line=dict(color="black", width=1)),
            hovertext=[f"exit {t['exit_reason']} @ {t['exit_price']:.4f}<br>{exit_t:%H:%M}"
                       f"<br>ret {t['ret_prct']:+.2f}% · MAE {t['MAE']:.1f}% · MFE {t['MFE']:.1f}%"],
            hoverinfo="text"), row=1, col=1)

    fig.update_layout(title=title, template="plotly_white", height=800,
                      xaxis_rangeslider_visible=False, hovermode="closest",
                      legend=dict(orientation="v", x=1.01, y=1))
    fig.update_yaxes(title_text="precio", row=1, col=1)
    fig.update_yaxes(title_text="volumen", row=2, col=1)

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(path, include_plotlyjs=True)
    if open_browser:
        webbrowser.open(path.resolve().as_uri())
    return path
