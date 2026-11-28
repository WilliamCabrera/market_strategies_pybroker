import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

/* Primitivas de gráficos en SVG (barras, dispersión, escala divergente) para el análisis.
   Las series temporales largas usan lightweight-charts (TimeLines.tsx). */

/** Ancho del contenedor (responsive). */
export function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useLayoutEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    ro.observe(ref.current);
    setW(Math.floor(ref.current.getBoundingClientRect().width));
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

/** Tooltip que sigue al ratón (portal, posición fija). */
export function useTip() {
  const [tip, setTip] = useState<{ x: number; y: number; content: ReactNode } | null>(null);
  const show = (e: React.MouseEvent, content: ReactNode) => setTip({ x: e.clientX, y: e.clientY, content });
  const hide = () => setTip(null);
  const node = tip
    ? createPortal(
        <div className="tip" style={{ left: Math.min(tip.x + 14, window.innerWidth - 300), top: tip.y + 16 > window.innerHeight - 120 ? tip.y - 110 : tip.y + 16 }}>
          {tip.content}
        </div>,
        document.body,
      )
    : null;
  return { show, hide, node };
}

/** Color de fondo de una celda divergente: azul = positivo, rojo = negativo, gris = 0. */
export function divColor(v: number | null | undefined, max: number): string {
  if (v === null || v === undefined || !Number.isFinite(v) || !max) return "var(--surface-2)";
  const p = Math.min(Math.abs(v) / max, 1);
  const pct = Math.round(12 + p * 78);
  return `color-mix(in oklab, var(${v >= 0 ? "--div-pos" : "--div-neg"}) ${pct}%, var(--div-mid))`;
}

/** Tinta legible sobre divColor. */
export function divInk(v: number | null | undefined, max: number): string {
  if (v === null || v === undefined || !Number.isFinite(v) || !max) return "var(--text-muted)";
  return Math.abs(v) / max > 0.55 ? "#fff" : "var(--text-primary)";
}

/** Escala de colores robusta: percentil 95 del valor absoluto (un outlier no lava el resto). */
export function robustMax(values: (number | null | undefined)[]): number {
  const a = values.filter((v): v is number => typeof v === "number" && Number.isFinite(v)).map(Math.abs).sort((x, y) => x - y);
  if (!a.length) return 0;
  return a[Math.min(a.length - 1, Math.floor(a.length * 0.95))] || a[a.length - 1];
}

function niceTicks(lo: number, hi: number, n = 4): number[] {
  if (lo === hi) { lo -= 1; hi += 1; }
  const raw = (hi - lo) / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}

/** Barra con esquinas redondeadas (4px) solo en el extremo de datos; base recta sobre el eje. */
function barPath(x: number, w: number, y0: number, y1: number, r = 4): string {
  const h = Math.abs(y1 - y0);
  const rr = Math.min(r, w / 2, h);
  if (y1 <= y0) {
    // hacia arriba
    return `M${x},${y0} V${y1 + rr} Q${x},${y1} ${x + rr},${y1} H${x + w - rr} Q${x + w},${y1} ${x + w},${y1 + rr} V${y0} Z`;
  }
  return `M${x},${y0} V${y1 - rr} Q${x},${y1} ${x + rr},${y1} H${x + w - rr} Q${x + w},${y1} ${x + w},${y1 - rr} V${y0} Z`;
}

export interface BarSeries {
  name: string;
  /** color fijo; sin color = divergente por signo (azul +, rojo −) */
  color?: string;
}

export interface BarDatum {
  label: string;
  values: (number | null)[];
  tip?: ReactNode;
}

interface BarProps {
  data: BarDatum[];
  series: BarSeries[];
  height?: number;
  format: (v: number) => string;
  /** etiqueta de valor encima de cada barra (solo si caben) */
  showValues?: boolean;
  onClick?: (d: BarDatum) => void;
}

/** Barras verticales (agrupadas si hay varias series), eje en 0, rejilla discreta y tooltip. */
export function BarChart({ data, series, height = 220, format, showValues = false, onClick }: BarProps) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const { show, hide, node } = useTip();
  const [hover, setHover] = useState<number | null>(null);
  const vals = data.flatMap((d) => d.values).filter((v): v is number => v !== null && Number.isFinite(v));
  const lo = Math.min(0, ...vals);
  const hi = Math.max(0, ...vals);
  const ticks = niceTicks(lo, hi);
  const yMin = Math.min(lo, ticks[0]);
  const yMax = Math.max(hi, ticks[ticks.length - 1]);
  const m = { l: 58, r: 8, t: showValues ? 18 : 8, b: showValues && lo < 0 ? 40 : 26 };
  const iw = Math.max(0, width - m.l - m.r);
  const ih = height - m.t - m.b;
  const y = (v: number) => m.t + (yMax === yMin ? ih / 2 : ((yMax - v) / (yMax - yMin)) * ih);
  const band = data.length ? iw / data.length : 0;
  const gap = Math.max(2, Math.min(band * 0.25, 14));
  const groupW = Math.max(1, band - gap);
  const bw = Math.max(1, (groupW - (series.length - 1) * 2) / series.length);
  const labelEvery = Math.max(1, Math.ceil(data.length / Math.max(1, Math.floor(iw / 44))));
  const fill = (s: BarSeries, v: number) => s.color ?? (v >= 0 ? "var(--bar-pos)" : "var(--bar-neg)");

  return (
    <div ref={ref} className="svg-chart" style={{ height }}>
      {width > 0 && (
        <svg width={width} height={height} role="img" onMouseLeave={() => { hide(); setHover(null); }}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={m.l} x2={width - m.r} y1={y(t)} y2={y(t)} stroke={t === 0 ? "var(--border-strong)" : "var(--grid)"} />
              <text x={m.l - 8} y={y(t)} dy="0.32em" textAnchor="end" className="axis">{format(t)}</text>
            </g>
          ))}
          {data.map((d, i) => {
            const x0 = m.l + i * band + gap / 2;
            return (
              <g key={d.label + i} style={{ cursor: onClick ? "pointer" : undefined }} onClick={() => onClick?.(d)}>
                {hover === i && <rect x={m.l + i * band} y={m.t} width={band} height={ih} fill="var(--surface-3)" opacity={0.5} />}
                {d.values.map((v, k) =>
                  v === null || !Number.isFinite(v) || v === 0 ? null : (
                    <path key={k} d={barPath(x0 + k * (bw + 2), bw, y(0), y(v), Math.min(4, bw / 2))} fill={fill(series[k], v)} />
                  ),
                )}
                {showValues && series.length === 1 && d.values[0] !== null && bw >= 26 && (
                  <text x={x0 + bw / 2} y={y(d.values[0]!) + (d.values[0]! >= 0 ? -5 : 13)} textAnchor="middle" className="val-label">
                    {format(d.values[0]!)}
                  </text>
                )}
                {i % labelEvery === 0 && (
                  <text x={m.l + i * band + band / 2} y={height - 8} textAnchor="middle" className="axis">{d.label}</text>
                )}
                {/* zona de hover más grande que la barra */}
                <rect
                  x={m.l + i * band} y={m.t} width={band} height={ih} fill="transparent"
                  onMouseMove={(e) => {
                    setHover(i);
                    show(e, d.tip ?? (
                      <>
                        <b>{d.label}</b>
                        {series.map((s, k) => <div key={s.name}>{s.name}: {d.values[k] === null ? "—" : format(d.values[k]!)}</div>)}
                      </>
                    ));
                  }}
                />
              </g>
            );
          })}
        </svg>
      )}
      {node}
    </div>
  );
}

interface ScatterProps {
  points: { x: number; y: number; label: string }[];
  xLabel: string;
  yLabel: string;
  format: (v: number) => string;
  /** recta de regresión y = a + b·x */
  fit?: { a: number; b: number } | null;
  height?: number;
}

/** Dispersión (p. ej. retorno diario estrategia vs benchmark) con recta de regresión. */
export function Scatter({ points, xLabel, yLabel, format, fit, height = 300 }: ScatterProps) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const { show, hide, node } = useTip();
  if (!points.length) return <div className="muted">Sin datos.</div>;
  const q = (a: number[], p: number) => { const s = [...a].sort((x, y) => x - y); return s[Math.min(s.length - 1, Math.floor(s.length * p))]; };
  // recorta al percentil 0.5–99.5 para que los outliers no aplasten la nube (se dibujan en el borde)
  const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
  const xr = [Math.min(0, q(xs, 0.005)), Math.max(0, q(xs, 0.995))];
  const yr = [Math.min(0, q(ys, 0.005)), Math.max(0, q(ys, 0.995))];
  const xt = niceTicks(xr[0], xr[1]), yt = niceTicks(yr[0], yr[1]);
  const x0 = Math.min(xr[0], xt[0]), x1 = Math.max(xr[1], xt[xt.length - 1]);
  const y0 = Math.min(yr[0], yt[0]), y1 = Math.max(yr[1], yt[yt.length - 1]);
  const m = { l: 54, r: 12, t: 10, b: 34 };
  const iw = Math.max(0, width - m.l - m.r), ih = height - m.t - m.b;
  const X = (v: number) => m.l + ((Math.min(Math.max(v, x0), x1) - x0) / (x1 - x0)) * iw;
  const Y = (v: number) => m.t + ((y1 - Math.min(Math.max(v, y0), y1)) / (y1 - y0)) * ih;
  return (
    <div ref={ref} className="svg-chart" style={{ height }}>
      {width > 0 && (
        <svg width={width} height={height} role="img" onMouseLeave={hide}>
          {yt.map((t) => (
            <g key={`y${t}`}>
              <line x1={m.l} x2={width - m.r} y1={Y(t)} y2={Y(t)} stroke={t === 0 ? "var(--border-strong)" : "var(--grid)"} />
              <text x={m.l - 8} y={Y(t)} dy="0.32em" textAnchor="end" className="axis">{format(t)}</text>
            </g>
          ))}
          {xt.map((t) => (
            <g key={`x${t}`}>
              <line y1={m.t} y2={m.t + ih} x1={X(t)} x2={X(t)} stroke={t === 0 ? "var(--border-strong)" : "var(--grid)"} />
              <text x={X(t)} y={m.t + ih + 14} textAnchor="middle" className="axis">{format(t)}</text>
            </g>
          ))}
          <text x={m.l + iw / 2} y={height - 3} textAnchor="middle" className="axis">{xLabel}</text>
          <text transform={`translate(11 ${m.t + ih / 2}) rotate(-90)`} textAnchor="middle" className="axis">{yLabel}</text>
          {points.map((p, i) => (
            <circle
              key={i} cx={X(p.x)} cy={Y(p.y)} r={3.2} fill="var(--series-1)" fillOpacity={0.55}
              stroke="var(--surface-1)" strokeWidth={1}
              onMouseMove={(e) => show(e, <><b>{p.label}</b><div>{xLabel}: {format(p.x)}</div><div>{yLabel}: {format(p.y)}</div></>)}
            />
          ))}
          {fit && (
            <line x1={X(x0)} y1={Y(fit.a + fit.b * x0)} x2={X(x1)} y2={Y(fit.a + fit.b * x1)} stroke="var(--series-2)" strokeWidth={2} />
          )}
        </svg>
      )}
      {node}
    </div>
  );
}

/** Mínimos cuadrados y = a + b·x. */
export function linFit(points: { x: number; y: number }[]): { a: number; b: number } | null {
  const n = points.length;
  if (n < 3) return null;
  const mx = points.reduce((s, p) => s + p.x, 0) / n;
  const my = points.reduce((s, p) => s + p.y, 0) / n;
  let sxy = 0, sxx = 0;
  for (const p of points) { sxy += (p.x - mx) * (p.y - my); sxx += (p.x - mx) ** 2; }
  if (!sxx) return null;
  const b = sxy / sxx;
  return { a: my - b * mx, b };
}

/** Segmented control genérico. */
export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div className="segmented compact" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} className={value === o.value ? "on" : ""} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}

/** Pequeño efecto para tareas con AbortController. */
export function useAbortable(fn: (signal: AbortSignal) => Promise<void> | void, deps: unknown[]) {
  useEffect(() => {
    const ac = new AbortController();
    fn(ac.signal);
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}
