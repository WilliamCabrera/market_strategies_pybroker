import { useEffect, useRef, useState } from "react";
import { ColorType, CrosshairMode, LineSeries, LineStyle, createChart, type ISeriesApi, type Time } from "lightweight-charts";
import { chartColors, type Theme } from "../theme";

export interface TimeLine {
  name: string;
  /** variable CSS o color */
  color: string;
  data: { date: string; value: number | null }[];
  width?: 1 | 2 | 3 | 4;
  dashed?: boolean;
}

interface Props {
  lines: TimeLine[];
  height?: number;
  theme: Theme;
  format: (v: number) => string;
  /** líneas horizontales de referencia (p. ej. 0) */
  refs?: number[];
}

const resolve = (c: string) => (c.startsWith("var(") ? getComputedStyle(document.documentElement).getPropertyValue(c.slice(4, -1)).trim() : c);

/** Varias series temporales en UN eje (misma unidad), con leyenda que muestra el valor bajo el cursor. */
export function TimeLines({ lines, height = 300, theme, format, refs = [] }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ date: string; values: (number | undefined)[] } | null>(null);

  useEffect(() => {
    if (!el.current) return;
    const c = chartColors();
    const chart = createChart(el.current, {
      height, autoSize: true,
      layout: { background: { type: ColorType.Solid, color: c.surface }, textColor: c.text, fontFamily: c.font, fontSize: 11, attributionLogo: false },
      grid: { vertLines: { visible: false }, horzLines: { color: c.grid } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderVisible: false, rightOffset: 2 },
      crosshair: { mode: CrosshairMode.Normal, vertLine: { color: c.border, labelBackgroundColor: c.muted }, horzLine: { color: c.border, labelBackgroundColor: c.muted } },
      localization: { priceFormatter: format, locale: "es-ES" },
    });
    const series: ISeriesApi<"Line">[] = lines.map((l) => {
      const s = chart.addSeries(LineSeries, {
        color: resolve(l.color), lineWidth: l.width ?? 2, lineStyle: l.dashed ? LineStyle.Dashed : LineStyle.Solid,
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerRadius: 4,
      });
      s.setData(l.data.filter((d) => d.value !== null && Number.isFinite(d.value)).map((d) => ({ time: d.date as Time, value: d.value as number })));
      return s;
    });
    if (series[0]) refs.forEach((r) => series[0].createPriceLine({ price: r, color: c.border, lineWidth: 1, lineStyle: LineStyle.Solid, axisLabelVisible: false }));
    chart.timeScale().fitContent();
    const maps = lines.map((l) => new Map(l.data.map((d) => [d.date, d.value ?? undefined])));
    chart.subscribeCrosshairMove((p) => {
      if (!p.time) return setHover(null);
      const date = String(p.time);
      setHover({ date, values: maps.map((m) => m.get(date)) });
    });
    return () => chart.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lines, theme, height]);

  const lastDate = lines[0]?.data.at(-1)?.date ?? "";
  const h = hover ?? { date: lastDate, values: lines.map((l) => l.data.at(-1)?.value ?? undefined) };
  return (
    <>
      <div className="legend" style={{ marginBottom: 8 }}>
        <span className="mono muted">{h.date}</span>
        {lines.map((l, i) => (
          <span className="item" key={l.name}>
            <span className="swatch" style={l.dashed ? { background: "none", height: 0, borderTop: `2px dashed ${l.color}` } : { background: l.color }} />
            {l.name} <span className="val">{h.values[i] === undefined || h.values[i] === null ? "—" : format(h.values[i] as number)}</span>
          </span>
        ))}
      </div>
      <div ref={el} className="chart" style={{ height }} />
    </>
  );
}
