import { useEffect, useRef, useState } from "react";
import {
  AreaSeries,
  ColorType,
  CrosshairMode,
  LineSeries,
  PriceScaleMode,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type MouseEventParams,
  type Time,
} from "lightweight-charts";
import type { DailyPoint } from "../api";
import { chartColors, type Theme } from "../theme";
import { fmtPct, fmtUsd } from "../format";

interface Props {
  strategy: DailyPoint[];
  benchmark?: DailyPoint[];
  benchmarkLabel?: string;
  theme: Theme;
}

interface Hover {
  date: string;
  s?: number;
  b?: number;
  sdd?: number;
  bdd?: number;
}

function baseOptions(height: number) {
  const c = chartColors();
  return {
    height,
    autoSize: true,
    layout: { background: { type: ColorType.Solid, color: c.surface }, textColor: c.text, fontFamily: c.font, fontSize: 11, attributionLogo: false },
    grid: { vertLines: { visible: false }, horzLines: { color: c.grid } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderVisible: false, rightOffset: 2 },
    crosshair: { mode: CrosshairMode.Magnet, vertLine: { color: c.border, labelBackgroundColor: c.muted }, horzLine: { color: c.border, labelBackgroundColor: c.muted } },
    handleScroll: true,
    handleScale: true,
  };
}

/** Equity de la estrategia vs buy & hold (mismo eje en $) + drawdown (%) sincronizado debajo. */
export function EquityChart({ strategy, benchmark, benchmarkLabel, theme }: Props) {
  const eqRef = useRef<HTMLDivElement>(null);
  const ddRef = useRef<HTMLDivElement>(null);
  const [log, setLog] = useState(false);
  const [hover, setHover] = useState<Hover | null>(null);
  const charts = useRef<{ eq?: IChartApi; dd?: IChartApi }>({});

  useEffect(() => {
    if (!eqRef.current || !ddRef.current) return;
    const c = chartColors();
    const eq = createChart(eqRef.current, baseOptions(340));
    const dd = createChart(ddRef.current, baseOptions(150));
    eq.applyOptions({ rightPriceScale: { mode: log ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal }, localization: { locale: "es-ES", priceFormatter: (v: number) => fmtUsd(v, true) } });
    dd.applyOptions({ localization: { locale: "es-ES", priceFormatter: (v: number) => `${v.toFixed(1)}%` } });
    charts.current = { eq, dd };

    const sEq = eq.addSeries(LineSeries, { color: c.s1, lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
    sEq.setData(strategy.map((d) => ({ time: d.date as Time, value: d.equity })));
    const sDd = dd.addSeries(AreaSeries, {
      lineColor: c.s1, topColor: `${c.s1}00`, bottomColor: `${c.s1}55`, lineWidth: 2,
      priceLineVisible: false, invertFilledArea: true,
    });
    sDd.setData(strategy.map((d) => ({ time: d.date as Time, value: d.drawdown_pct })));

    let bEq: ISeriesApi<"Line"> | undefined;
    let bDd: ISeriesApi<"Line"> | undefined;
    if (benchmark?.length) {
      bEq = eq.addSeries(LineSeries, { color: c.s2, lineWidth: 2, priceLineVisible: false, lastValueVisible: true });
      bEq.setData(benchmark.map((d) => ({ time: d.date as Time, value: d.equity })));
      bDd = dd.addSeries(LineSeries, { color: c.s2, lineWidth: 2, priceLineVisible: false, lastValueVisible: false });
      bDd.setData(benchmark.map((d) => ({ time: d.date as Time, value: d.drawdown_pct })));
    }
    eq.timeScale().fitContent();
    dd.timeScale().fitContent();

    // sincroniza zoom/scroll y crosshair entre los dos paneles
    let syncing = false;
    const sync = (to: IChartApi) => (range: { from: Time; to: Time } | null) => {
      if (syncing || !range) return;
      syncing = true;
      to.timeScale().setVisibleRange(range);
      syncing = false;
    };
    eq.timeScale().subscribeVisibleTimeRangeChange(sync(dd));
    dd.timeScale().subscribeVisibleTimeRangeChange(sync(eq));

    const byDate = new Map(strategy.map((d) => [d.date, d]));
    const bByDate = new Map((benchmark ?? []).map((d) => [d.date, d]));
    const onMove = (other: IChartApi, otherSeries: ISeriesApi<"Line"> | ISeriesApi<"Area">) => (p: MouseEventParams) => {
      if (!p.time) {
        setHover(null);
        other.clearCrosshairPosition();
        return;
      }
      const date = String(p.time);
      const s = byDate.get(date);
      const b = bByDate.get(date);
      setHover({ date, s: s?.equity, b: b?.equity, sdd: s?.drawdown_pct, bdd: b?.drawdown_pct });
      const v = otherSeries === sDd ? s?.drawdown_pct : s?.equity;
      if (v !== undefined) other.setCrosshairPosition(v, p.time, otherSeries);
    };
    eq.subscribeCrosshairMove(onMove(dd, sDd));
    dd.subscribeCrosshairMove(onMove(eq, sEq));

    return () => {
      eq.remove();
      dd.remove();
      charts.current = {};
    };
  }, [strategy, benchmark, theme, log]);

  const last = strategy.at(-1);
  const bLast = benchmark?.at(-1);
  const h = hover ?? { date: last?.date ?? "", s: last?.equity, b: bLast?.equity, sdd: last?.drawdown_pct, bdd: bLast?.drawdown_pct };

  return (
    <div className="card">
      <div className="card-head">
        <h3>Curva de equity</h3>
        <div className="toolbar">
          <div className="legend" aria-label="Leyenda">
            <span className="mono muted">{h.date}</span>
            <span className="item"><span className="swatch" style={{ background: "var(--series-1)" }} />Estrategia <span className="val">{fmtUsd(h.s)}</span></span>
            {benchmark?.length ? (
              <span className="item"><span className="swatch" style={{ background: "var(--series-2)" }} />Buy & hold {benchmarkLabel} <span className="val">{fmtUsd(h.b)}</span></span>
            ) : null}
          </div>
          <div className="segmented" role="group" aria-label="Escala">
            <button className={!log ? "on" : ""} onClick={() => setLog(false)}>Lineal</button>
            <button className={log ? "on" : ""} onClick={() => setLog(true)}>Log</button>
          </div>
        </div>
      </div>
      <div className="card-body">
        <div ref={eqRef} className="chart" style={{ height: 340 }} />
        <div className="legend" style={{ margin: "10px 0 4px" }}>
          <span>Drawdown</span>
          <span className="item"><span className="swatch" style={{ background: "var(--series-1)" }} />Estrategia <span className="val">{fmtPct(h.sdd)}</span></span>
          {benchmark?.length ? (
            <span className="item"><span className="swatch" style={{ background: "var(--series-2)" }} />{benchmarkLabel} <span className="val">{fmtPct(h.bdd)}</span></span>
          ) : null}
        </div>
        <div ref={ddRef} className="chart" style={{ height: 150 }} />
      </div>
    </div>
  );
}
