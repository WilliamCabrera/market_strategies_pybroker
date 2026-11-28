import { useEffect, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  createSeriesMarkers,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { api, type Bar, type BarsResponse, type Row } from "../api";
import { chartColors, type Theme } from "../theme";
import { fmtDateTime, fmtNum, fmtPct, fmtUsd, isNum, wallClockSeconds } from "../format";

interface Props {
  trade: Row;
  strategy: string;
  params: string;
  stops: string;
  timeframe: string;
  theme: Theme;
  onClose: () => void;
}

const num = (r: Row, k: string) => (isNum(r[k]) ? (r[k] as number) : undefined);
const str = (r: Row, k: string) => (typeof r[k] === "string" ? (r[k] as string) : "");

/** Vela que contiene el instante t (o la última anterior): los marcadores deben caer en una vela. */
function snap(times: number[], t: number): number {
  let lo = 0, hi = times.length - 1, ans = times[0];
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) { ans = times[mid]; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

/** Gráfico del día del trade: velas + volumen, entrada, salida, stop loss y take profit. */
export function TradeChart({ trade, strategy, params, stops, timeframe, theme, onClose }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [tf, setTf] = useState(timeframe);
  const [data, setData] = useState<BarsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const ticker = str(trade, "ticker");
  const date = str(trade, "date");

  useEffect(() => {
    const ac = new AbortController();
    setError(null);
    setData(null);
    api
      .bars({ ticker, date, timeframe: tf, strategy, params, stops, trades_timeframe: timeframe }, ac.signal)
      .then(setData)
      .catch((e) => !ac.signal.aborted && setError(String(e.message ?? e)));
    return () => ac.abort();
  }, [ticker, date, tf, strategy, params, stops, timeframe]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (!ref.current || !data?.bars.length) return;
    const c = chartColors();
    const chart = createChart(ref.current, {
      autoSize: true,
      height: 460,
      layout: { background: { type: ColorType.Solid, color: c.surface }, textColor: c.text, fontFamily: c.font, fontSize: 11, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: c.grid } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.08, bottom: 0.24 } },
      timeScale: { borderVisible: false, timeVisible: true, secondsVisible: false },
      crosshair: { mode: CrosshairMode.Normal },
    });

    const bars: Bar[] = data.bars;
    const times = bars.map((b) => wallClockSeconds(b.window_start));
    const up = c.good, down = c.critical;
    const candles = chart.addSeries(CandlestickSeries, {
      upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down,
      priceLineVisible: false,
    });
    candles.setData(bars.map((b, i) => ({ time: times[i] as UTCTimestamp, open: b.open, high: b.high, low: b.low, close: b.close })));

    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false, priceLineVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    vol.setData(bars.map((b, i) => ({ time: times[i] as UTCTimestamp, value: b.volume, color: `${b.close >= b.open ? up : down}55` })));

    // umbral de gap (cierre previo × (1 + gap))
    const pdc = num(trade, "previous_day_close");
    const gap = num(trade, "gap_percentage");
    if (pdc && gap !== undefined) {
      candles.createPriceLine({ price: pdc * (1 + gap / 100), color: c.muted, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: true, title: `Gap ${gap}%` });
    }

    // todos los trades del día; el seleccionado con sus niveles
    const dayTrades = (data.trades?.length ? data.trades : [trade]).slice().sort((a, b) => str(a, "entry_time").localeCompare(str(b, "entry_time")));
    const selKey = str(trade, "entry_time");
    const markers: SeriesMarker<Time>[] = [];
    dayTrades.forEach((t, i) => {
      const sel = str(t, "entry_time") === selKey;
      const short = str(t, "side") !== "long";
      const ret = num(t, "return") ?? 0;
      const eT = snap(times, wallClockSeconds(str(t, "entry_time")));
      const xT = snap(times, wallClockSeconds(str(t, "exit_time")));
      markers.push({
        time: eT as UTCTimestamp, position: short ? "aboveBar" : "belowBar", shape: short ? "arrowDown" : "arrowUp",
        color: sel ? c.s1 : c.muted, size: sel ? 1.4 : 1,
        text: `#${i + 1} ${short ? "Short" : "Long"} ${fmtNum(num(t, "entry_price"))}`,
      });
      markers.push({
        time: xT as UTCTimestamp, position: short ? "belowBar" : "aboveBar", shape: "circle",
        color: sel ? (ret >= 0 ? c.good : c.critical) : c.muted, size: sel ? 1.2 : 0.8,
        text: `Exit ${fmtNum(num(t, "exit_price"))} (${str(t, "exit_reason")})`,
      });
      if (!sel) return;
      const span = (price: number | undefined, color: string, title: string, style: LineStyle) => {
        if (!price || price <= 0) return;
        const s = chart.addSeries(LineSeries, {
          color, lineWidth: 2, lineStyle: style, priceLineVisible: false, lastValueVisible: true, title,
          crosshairMarkerVisible: false, pointMarkersVisible: false,
        });
        const end = xT > eT ? xT : (times.find((x) => x > eT) ?? eT + 60);
        s.setData([{ time: eT as UTCTimestamp, value: price }, { time: end as UTCTimestamp, value: price }]);
      };
      span(num(t, "stop_loss_price"), c.critical, "Stop", LineStyle.Dashed);
      span(num(t, "take_profit_price"), c.good, "Target", LineStyle.Dashed);
      span(num(t, "entry_price"), c.s1, "Entry", LineStyle.Dotted);
    });
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    createSeriesMarkers(candles, markers);
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [data, trade, theme]);

  const ret = num(trade, "ret_prct");
  const pnl = num(trade, "net_pnl_usd");
  return (
    <div className="overlay" onClick={onClose} role="dialog" aria-modal="true" aria-label={`Gráfico ${ticker} ${date}`}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>
              {ticker} <span className="muted" style={{ fontWeight: 450 }}>· {date} · {str(trade, "side")}</span>
            </h3>
            <div className="muted" style={{ fontSize: 12.5, marginTop: 2 }}>Hora de Nueva York · premarket desde 04:00</div>
          </div>
          <div className="toolbar">
            <div className="segmented" role="group" aria-label="Timeframe">
              {["1min", "15min"].map((x) => (
                <button key={x} className={tf === x ? "on" : ""} onClick={() => setTf(x)}>{x}</button>
              ))}
            </div>
            <button className="btn icon" onClick={onClose} aria-label="Cerrar">✕</button>
          </div>
        </div>
        <div className="facts">
          <span>Entrada <b>{fmtDateTime(trade.entry_time)}</b> @ <b>{fmtNum(num(trade, "entry_price"))}</b></span>
          <span>Salida <b>{fmtDateTime(trade.exit_time)}</b> @ <b>{fmtNum(num(trade, "exit_price"))}</b> ({str(trade, "exit_reason")})</span>
          <span>Stop <b>{fmtNum(num(trade, "stop_loss_price"))}</b></span>
          {num(trade, "take_profit_price") ? <span>Target <b>{fmtNum(num(trade, "take_profit_price"))}</b></span> : null}
          <span>Retorno <b className={ret !== undefined ? (ret >= 0 ? "pos" : "neg") : ""}>{fmtPct(ret, true)}</b></span>
          {pnl !== undefined && <span>P&L cuenta <b className={pnl >= 0 ? "pos" : "neg"}>{fmtUsd(pnl)}</b> ({fmtNum(num(trade, "shares"))} acc.)</span>}
          <span>MAE <b>{fmtPct(trade.MAE)}</b> · MFE <b>{fmtPct(trade.MFE)}</b></span>
        </div>
        <div style={{ padding: "0 12px 16px" }}>
          {error && <div className="banner">{error}</div>}
          {!data && !error && <div className="skeleton" style={{ height: 460 }} />}
          {data && !data.bars.length && <div className="muted">Sin velas para este día.</div>}
          <div ref={ref} className="chart" style={{ height: data?.bars.length ? 460 : 0 }} />
        </div>
      </div>
    </div>
  );
}
