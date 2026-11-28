import { useMemo, useState } from "react";
import type { AnalysisResponse, DayRow } from "../api";
import { fmtNum, fmtPct, fmtUsd } from "../format";
import { BarChart, Segmented, divColor, divInk, robustMax, useTip, useWidth } from "./charts";
import { InfoTip } from "./InfoTip";

const MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const sp = (v: number | null | undefined) => fmtPct(v, true);
const su = (v: number | null | undefined) => (typeof v === "number" && v > 0 ? "+" : "") + fmtUsd(v, true);

/** P&L por año, mes y día + estacionalidad. */
export function CalendarTab({ a }: { a: AnalysisResponse }) {
  return (
    <>
      <Yearly a={a} />
      <MonthlyHeatmap a={a} />
      <DailyCalendar days={a.calendar.daily} />
      <div className="grid-2">
        <Seasonality a={a} />
        <DailyDistribution a={a} />
      </div>
      <BestWorstDays days={a.calendar.daily} />
    </>
  );
}

function Yearly({ a }: { a: AnalysisResponse }) {
  const [unit, setUnit] = useState<"pct" | "usd">("pct");
  const b = a.benchmark;
  const bYear = new Map((b?.yearly ?? []).map((y) => [y.year, y.return_pct]));
  const rows = a.calendar.yearly;
  const data = rows.map((y) => ({
    label: String(y.year),
    values: unit === "pct" ? [y.return_pct, ...(b ? [bYear.get(y.year) ?? null] : [])] : [y.pnl_usd],
    tip: (
      <>
        <b>{y.year}</b>
        <div>Retorno: {sp(y.return_pct)} · P&L {su(y.pnl_usd)}</div>
        {b && <div>B&H {b.symbol}: {sp(bYear.get(y.year))}</div>}
        <div>{y.trades} trades · win rate {fmtPct(y.win_rate)}</div>
        <div>{y.green_days} días verdes · {y.red_days} rojos</div>
      </>
    ),
  }));
  const series = unit === "pct" && b ? [{ name: "Estrategia", color: "var(--series-1)" }, { name: `B&H ${b.symbol}`, color: "var(--series-2)" }] : [{ name: unit === "pct" ? "Retorno" : "P&L" }];
  return (
    <div className="card">
      <div className="card-head">
        <h3>Ganancias y pérdidas por año</h3>
        <div className="toolbar">
          {unit === "pct" && b && (
            <div className="legend">
              <span className="item"><span className="swatch" style={{ background: "var(--series-1)" }} />Estrategia</span>
              <span className="item"><span className="swatch" style={{ background: "var(--series-2)" }} />B&H {b.symbol}</span>
            </div>
          )}
          <Segmented label="Unidad" value={unit} onChange={setUnit} options={[{ value: "pct", label: "%" }, { value: "usd", label: "$" }]} />
        </div>
      </div>
      <div className="card-body">
        <BarChart data={data} series={series} height={220} showValues format={unit === "pct" ? (v) => fmtPct(v, true) : (v) => fmtUsd(v, true)} />
        <div className="table-scroll">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Año</th><th>Retorno</th>{b && <th>B&H {b.symbol}</th>}<th>P&L</th><th>Equity final</th><th>Trades</th><th>Win rate</th>
                <th>Días + / −</th><th>Mejor día</th><th>Peor día</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((y) => (
                <tr key={y.year}>
                  <td>{y.year}{y.days < 240 && <span className="muted"> · {y.days} días</span>}</td>
                  <td className={y.return_pct >= 0 ? "pos" : "neg"}>{sp(y.return_pct)}</td>
                  {b && <td>{sp(bYear.get(y.year))}</td>}
                  <td className={y.pnl_usd >= 0 ? "pos" : "neg"}>{su(y.pnl_usd)}</td>
                  <td>{fmtUsd(y.end_equity, true)}</td>
                  <td>{y.trades.toLocaleString("en-US")}</td>
                  <td>{fmtPct(y.win_rate)}</td>
                  <td>{y.green_days} / {y.red_days}</td>
                  <td>{sp(y.best_day_pct)}</td>
                  <td>{sp(y.worst_day_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

type HeatMode = "pct" | "usd" | "excess" | "bench";

function MonthlyHeatmap({ a }: { a: AnalysisResponse }) {
  const [mode, setMode] = useState<HeatMode>("pct");
  const b = a.benchmark;
  const { show, hide, node } = useTip();
  const bm = new Map((b?.monthly ?? []).map((m) => [`${m.year}-${m.month}`, m.return_pct]));
  const by = new Map((b?.yearly ?? []).map((y) => [y.year, y.return_pct]));
  const sm = new Map(a.calendar.monthly.map((m) => [`${m.year}-${m.month}`, m]));
  const years = a.calendar.yearly.map((y) => y.year);
  const value = (year: number, month: number): number | null => {
    const m = sm.get(`${year}-${month}`);
    const bv = bm.get(`${year}-${month}`);
    if (mode === "bench") return bv ?? null;
    if (!m) return null;
    if (mode === "usd") return m.pnl_usd;
    if (mode === "excess") return bv === undefined ? null : m.return_pct - bv;
    return m.return_pct;
  };
  const yearValue = (year: number): number | null => {
    const y = a.calendar.yearly.find((r) => r.year === year);
    if (mode === "bench") return by.get(year) ?? null;
    if (!y) return null;
    if (mode === "usd") return y.pnl_usd;
    if (mode === "excess") return by.has(year) ? y.return_pct - by.get(year)! : null;
    return y.return_pct;
  };
  const all = years.flatMap((y) => MONTHS.map((_, i) => value(y, i + 1)));
  const max = robustMax(all);
  const fmt = mode === "usd" ? su : sp;
  const positive = all.filter((v) => v !== null && v > 0).length;
  const counted = all.filter((v) => v !== null).length;
  const opts: { value: HeatMode; label: string }[] = [{ value: "pct", label: "Retorno %" }, { value: "usd", label: "P&L $" }];
  if (b) opts.push({ value: "excess", label: `vs ${b.symbol}` }, { value: "bench", label: b.symbol });

  return (
    <div className="card">
      <div className="card-head">
        <h3>Retornos mensuales <InfoTip text="Retorno del mes = equity al cierre del último día del mes / equity al cierre del mes anterior − 1. 'vs B&H' = retorno de la estrategia − retorno del buy & hold ese mes (puntos %). Azul = positivo, rojo = negativo; la intensidad satura en el percentil 95." /></h3>
        <div className="toolbar">
          <span className="hint">{counted ? `${positive} de ${counted} meses positivos (${fmtNum((positive / counted) * 100)}%)` : ""}</span>
          <Segmented label="Valor" value={mode} onChange={setMode} options={opts} />
        </div>
      </div>
      <div className="card-body">
        <div className="table-scroll">
          <table className="heat">
            <thead>
              <tr><th />{MONTHS.map((m) => <th key={m}>{m}</th>)}<th className="sep">Año</th></tr>
            </thead>
            <tbody>
              {years.map((y) => (
                <tr key={y}>
                  <th>{y}</th>
                  {MONTHS.map((mName, i) => {
                    const v = value(y, i + 1);
                    const m = sm.get(`${y}-${i + 1}`);
                    return (
                      <td
                        key={mName}
                        style={{ background: divColor(v, max), color: divInk(v, max) }}
                        onMouseMove={(e) => m && show(e, (
                          <>
                            <b>{mName} {y}</b>
                            <div>Retorno: {sp(m.return_pct)} · P&L {su(m.pnl_usd)}</div>
                            {b && <div>B&H {b.symbol}: {sp(bm.get(`${y}-${i + 1}`))}</div>}
                            <div>{m.trades} trades · win rate {fmtPct(m.win_rate)}</div>
                            <div>{m.green_days} días verdes · {m.red_days} rojos</div>
                          </>
                        ))}
                        onMouseLeave={hide}
                      >
                        {v === null ? "" : fmt(v)}
                      </td>
                    );
                  })}
                  {(() => {
                    const v = yearValue(y);
                    return <td className="sep strong">{v === null ? "—" : fmt(v)}</td>;
                  })()}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      {node}
    </div>
  );
}

/** Calendario diario estilo "contribuciones": una fila por día de la semana, una columna por semana. */
function DailyCalendar({ days }: { days: DayRow[] }) {
  const [unit, setUnit] = useState<"usd" | "pct">("usd");
  const [ref, width] = useWidth<HTMLDivElement>();
  const { show, hide, node } = useTip();
  const byYear = useMemo(() => {
    const m = new Map<number, DayRow[]>();
    days.forEach((d) => {
      const y = Number(d.date.slice(0, 4));
      if (!m.has(y)) m.set(y, []);
      m.get(y)!.push(d);
    });
    return [...m.entries()].sort((x, y) => y[0] - x[0]);
  }, [days]);
  const val = (d: DayRow) => (unit === "usd" ? d.pnl_usd : d.return_pct);
  const max = robustMax(days.map(val));
  const cell = Math.max(8, Math.min(15, Math.floor((width - 40) / 54) - 2));
  const step = cell + 2;
  const WD = ["lun", "mar", "mié", "jue", "vie"];
  return (
    <div className="card">
      <div className="card-head">
        <h3>P&L diario <InfoTip text="Cada cuadrado es un día hábil; el P&L se asigna al día en que se cierran los trades. Gris = día sin cierres." /></h3>
        <div className="toolbar">
          <div className="legend">
            <span className="item"><span className="sq" style={{ background: divColor(-max, max) }} />pérdida</span>
            <span className="item"><span className="sq" style={{ background: "var(--surface-2)" }} />sin cierres</span>
            <span className="item"><span className="sq" style={{ background: divColor(max, max) }} />ganancia</span>
          </div>
          <Segmented label="Unidad" value={unit} onChange={setUnit} options={[{ value: "usd", label: "$" }, { value: "pct", label: "%" }]} />
        </div>
      </div>
      <div className="card-body" ref={ref}>
        {width > 0 && byYear.map(([year, ds]) => {
          const jan1 = new Date(Date.UTC(year, 0, 1));
          const offset = (jan1.getUTCDay() + 6) % 7; // lunes = 0
          const total = ds.reduce((s, d) => s + val(d), 0);
          return (
            <div key={year} className="cal-year">
              <div className="cal-title"><b>{year}</b> <span className="muted">{unit === "usd" ? su(total) : `${ds.filter((d) => d.pnl_usd > 0).length} días verdes · ${ds.filter((d) => d.pnl_usd < 0).length} rojos`}</span></div>
              <svg width={40 + 54 * step} height={5 * step + 16} role="img" aria-label={`P&L diario ${year}`} onMouseLeave={hide}>
                {WD.map((w, i) => <text key={w} x={0} y={16 + i * step + cell - 2} className="axis">{w}</text>)}
                {MONTHS.map((m, i) => {
                  const doy = (Date.UTC(year, i, 1) - jan1.getTime()) / 86400000;
                  return <text key={m} x={40 + Math.floor((doy + offset) / 7) * step} y={10} className="axis">{m}</text>;
                })}
                {ds.map((d) => {
                  const dt = new Date(`${d.date}T00:00:00Z`);
                  const wd = (dt.getUTCDay() + 6) % 7;
                  if (wd > 4) return null;
                  const doy = (dt.getTime() - jan1.getTime()) / 86400000;
                  const wk = Math.floor((doy + offset) / 7);
                  const v = d.pnl_usd === 0 ? null : val(d);
                  return (
                    <rect
                      key={d.date} x={40 + wk * step} y={16 + wd * step} width={cell} height={cell} rx={2}
                      fill={divColor(v, max)}
                      onMouseMove={(e) => show(e, <><b>{d.date}</b><div>P&L {su(d.pnl_usd)} · {sp(d.return_pct)}</div><div>{d.trades} trades cerrados · equity {fmtUsd(d.equity, true)}</div></>)}
                    />
                  );
                })}
              </svg>
            </div>
          );
        })}
      </div>
      {node}
    </div>
  );
}

function Seasonality({ a }: { a: AnalysisResponse }) {
  const data = a.seasonality.map((s) => ({
    label: s.label,
    values: [s.avg_return_pct],
    tip: <><b>{s.label}</b><div>Retorno medio {sp(s.avg_return_pct)} · mediana {sp(s.median_return_pct)}</div><div>Positivo en {fmtNum(s.positive_pct)}% de {s.years} años</div><div>P&L total {su(s.pnl_usd)}</div></>,
  }));
  return (
    <div className="card">
      <div className="card-head"><h3>Estacionalidad <InfoTip text="Retorno medio de cada mes del año sobre todos los años del periodo. Con pocos años es solo orientativo." /></h3><span className="hint">retorno medio por mes del año</span></div>
      <div className="card-body"><BarChart data={data} series={[{ name: "Retorno medio" }]} height={220} format={(v) => fmtPct(v, true)} /></div>
    </div>
  );
}

function DailyDistribution({ a }: { a: AnalysisResponse }) {
  const data = a.return_histogram.map((h) => ({
    label: `${((h.from + h.to) / 2).toFixed(1)}%`,
    values: [h.count * ((h.from + h.to) / 2 >= 0 ? 1 : -1)],
    tip: <><b>{fmtPct(h.from)} a {fmtPct(h.to)}</b><div>{h.count} días</div></>,
  }));
  const days = a.calendar.daily.filter((d) => d.pnl_usd !== 0).map((d) => d.return_pct);
  const mean = days.reduce((s, v) => s + v, 0) / (days.length || 1);
  const sd = Math.sqrt(days.reduce((s, v) => s + (v - mean) ** 2, 0) / (days.length || 1));
  const skew = sd ? days.reduce((s, v) => s + ((v - mean) / sd) ** 3, 0) / days.length : 0;
  return (
    <div className="card">
      <div className="card-head">
        <h3>Distribución de retornos diarios <InfoTip text="Histograma de los días con P&L (percentil 1–99). Barras hacia abajo = días negativos (la altura es el nº de días). Asimetría > 0: la cola derecha (días buenos) es más larga." /></h3>
        <span className="hint">media {sp(mean)} · σ {fmtPct(sd)} · asimetría {fmtNum(skew)}</span>
      </div>
      <div className="card-body"><BarChart data={data} series={[{ name: "Días" }]} height={220} format={(v) => fmtNum(Math.abs(v))} /></div>
    </div>
  );
}

function BestWorstDays({ days }: { days: DayRow[] }) {
  const sorted = [...days].filter((d) => d.pnl_usd !== 0).sort((x, y) => y.return_pct - x.return_pct);
  const best = sorted.slice(0, 8), worst = sorted.slice(-8).reverse();
  const T = ({ rows, title }: { rows: DayRow[]; title: string }) => (
    <div>
      <div className="section-title">{title}</div>
      <table className="grid-table compact">
        <thead><tr><th>Fecha</th><th>Retorno</th><th>P&L</th><th>Trades</th></tr></thead>
        <tbody>
          {rows.map((d) => (
            <tr key={d.date}><td>{d.date}</td><td className={d.return_pct >= 0 ? "pos" : "neg"}>{sp(d.return_pct)}</td><td>{su(d.pnl_usd)}</td><td>{d.trades}</td></tr>
          ))}
        </tbody>
      </table>
    </div>
  );
  return (
    <div className="card">
      <div className="card-head"><h3>Mejores y peores días</h3></div>
      <div className="card-body"><div className="sections"><T rows={best} title="Mejores" /><T rows={worst} title="Peores" /></div></div>
    </div>
  );
}
