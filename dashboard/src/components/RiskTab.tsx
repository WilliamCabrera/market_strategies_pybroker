import { useMemo, useState } from "react";
import type { AnalysisResponse } from "../api";
import { fmtNum, fmtPct, fmtUsd } from "../format";
import type { Theme } from "../theme";
import { BarChart, Scatter, Segmented, linFit } from "./charts";
import { InfoTip } from "./InfoTip";
import { TimeLines, type TimeLine } from "./TimeLines";

type RollMetric = "correlation" | "beta" | "sharpe" | "return";
const WINDOWS = [21, 63, 126, 252];

/** Relación con el mercado (buy & hold) y riesgo: correlación/beta móviles, dispersión, régimen y drawdowns. */
export function RiskTab({ a, theme, window, onWindow }: { a: AnalysisResponse; theme: Theme; window: number; onWindow: (w: number) => void }) {
  const b = a.benchmark;
  return (
    <>
      {a.benchmark_error && <div className="banner">{a.benchmark_error}</div>}
      {!b && !a.benchmark_error && <div className="banner">Elige un buy & hold en el panel (p. ej. SPY) para ver la relación con el mercado.</div>}
      {b && <MarketKpis a={a} />}
      <Rolling a={a} theme={theme} window={window} onWindow={onWindow} />
      {b && (
        <div className="grid-2">
          <ScatterCard a={a} />
          <Regime a={a} />
        </div>
      )}
      <Drawdowns a={a} />
    </>
  );
}

function MarketKpis({ a }: { a: AnalysisResponse }) {
  const b = a.benchmark!;
  const c = b.comparison as Record<string, number | null>;
  const corr = c.correlation;
  const verdict = corr === null || corr === undefined ? "" : Math.abs(corr) < 0.2 ? "prácticamente independiente del mercado" : corr > 0 ? "se mueve con el mercado" : "se mueve contra el mercado";
  const items = [
    { k: "correlation", label: `Correlación con ${b.symbol}`, v: fmtNum(corr), sub: verdict, help: "Correlación de los retornos diarios (−1 a 1). Cerca de 0 = la estrategia no depende de la dirección del mercado: diversifica bien una cartera de índices." },
    { k: "beta", label: "Beta", v: fmtNum(c.beta), sub: `por cada 1% de ${b.symbol}`, help: "Sensibilidad a los movimientos del benchmark: beta 0.5 = de media se mueve 0.5% cuando el benchmark se mueve 1%." },
    { k: "alpha", label: "Alpha anual", v: fmtPct(c.alpha_annual_pct, true), sub: "retorno no explicado por beta", help: "Retorno medio anualizado que no se explica por la exposición al benchmark (alpha de Jensen, sin tasa libre de riesgo)." },
    { k: "months", label: "Meses mejor que B&H", v: fmtPct(c.months_outperformed_pct), sub: `retorno exceso ${fmtPct(c.excess_return_pct, true)}`, help: "% de meses en que la estrategia rindió más que el buy & hold." },
  ];
  return (
    <div className="kpis">
      {items.map((i) => (
        <div className="card kpi" key={i.k}>
          <div className="label">{i.label}<InfoTip text={i.help} /></div>
          <div className="value">{i.v}</div>
          <div className="delta">{i.sub}</div>
        </div>
      ))}
    </div>
  );
}

function Rolling({ a, theme, window, onWindow }: { a: AnalysisResponse; theme: Theme; window: number; onWindow: (w: number) => void }) {
  const b = a.benchmark;
  const [metric, setMetric] = useState<RollMetric>(b ? "correlation" : "sharpe");
  const m = !b && (metric === "correlation" || metric === "beta") ? "sharpe" : metric;
  const lines: TimeLine[] = useMemo(() => {
    const r = a.rolling;
    if (m === "return") {
      const out: TimeLine[] = [{ name: "Estrategia", color: "var(--series-1)", data: r.map((x) => ({ date: x.date, value: x.return_pct })) }];
      if (b) out.push({ name: `B&H ${b.symbol}`, color: "var(--series-2)", data: r.map((x) => ({ date: x.date, value: x.bench_return_pct })) });
      return out;
    }
    const name = m === "correlation" ? `Correlación con ${b?.symbol}` : m === "beta" ? `Beta vs ${b?.symbol}` : "Sharpe";
    return [{ name, color: "var(--series-1)", data: r.map((x) => ({ date: x.date, value: x[m] })) }];
  }, [a, m, b]);
  const opts: { value: RollMetric; label: string }[] = [];
  if (b) opts.push({ value: "correlation", label: "Correlación" }, { value: "beta", label: "Beta" });
  opts.push({ value: "sharpe", label: "Sharpe" }, { value: "return", label: "Retorno" });
  const fmt = m === "return" ? (v: number) => fmtPct(v, true) : (v: number) => v.toFixed(2);
  return (
    <div className="card">
      <div className="card-head">
        <h3>Métricas móviles <InfoTip text="Calculadas sobre una ventana deslizante de N días hábiles (21 ≈ 1 mes, 63 ≈ 3 meses, 126 ≈ 6 meses, 252 ≈ 1 año). Muestran si la relación con el mercado o la calidad de la estrategia cambian con el tiempo." /></h3>
        <div className="toolbar">
          <Segmented label="Métrica" value={m} onChange={setMetric} options={opts} />
          <Segmented label="Ventana" value={String(window)} onChange={(v) => onWindow(Number(v))} options={WINDOWS.map((w) => ({ value: String(w), label: `${w}d` }))} />
        </div>
      </div>
      <div className="card-body">
        {a.rolling.length ? <TimeLines lines={lines} theme={theme} height={280} format={fmt} refs={[0]} /> : <div className="muted">El periodo es más corto que la ventana.</div>}
      </div>
    </div>
  );
}

function ScatterCard({ a }: { a: AnalysisResponse }) {
  const b = a.benchmark!;
  const pts = useMemo(() => b.scatter.map((p) => ({ x: p.b, y: p.s, label: p.date })), [b]);
  const fit = useMemo(() => linFit(pts), [pts]);
  return (
    <div className="card">
      <div className="card-head">
        <h3>Retorno diario vs {b.symbol} <InfoTip text="Cada punto es un día: eje X retorno del buy & hold, eje Y retorno de la estrategia. La recta naranja es la regresión (su pendiente es la beta). Una nube redonda y plana = sin relación con el mercado." /></h3>
        <span className="hint">{fit ? `y = ${fit.a.toFixed(3)} + ${fit.b.toFixed(3)}·x` : ""}</span>
      </div>
      <div className="card-body">
        <Scatter points={pts} fit={fit} xLabel={`${b.symbol} (%)`} yLabel="Estrategia (%)" format={(v) => `${v.toFixed(1)}%`} height={300} />
      </div>
    </div>
  );
}

function Regime({ a }: { a: AnalysisResponse }) {
  const b = a.benchmark!;
  const data = b.regime.map((r) => ({
    label: r.regime,
    values: [r.avg_strategy_pct, r.avg_benchmark_pct],
    tip: <><b>{b.symbol} {r.regime}</b><div>{r.months} meses</div><div>Estrategia {fmtPct(r.avg_strategy_pct, true)} de media · positiva {fmtPct(r.positive_pct)}</div><div>{b.symbol} {fmtPct(r.avg_benchmark_pct, true)} de media</div></>,
  }));
  return (
    <div className="card">
      <div className="card-head">
        <h3>Según el mercado <InfoTip text={`Meses agrupados por cómo fue ${b.symbol} ese mes (baja < −2 %, lateral, sube > 2 %) y retorno medio de la estrategia en cada grupo. ¿Funciona igual con el mercado bajista?`} /></h3>
        <div className="legend">
          <span className="item"><span className="swatch" style={{ background: "var(--series-1)" }} />Estrategia</span>
          <span className="item"><span className="swatch" style={{ background: "var(--series-2)" }} />{b.symbol}</span>
        </div>
      </div>
      <div className="card-body">
        <BarChart data={data} series={[{ name: "Estrategia", color: "var(--series-1)" }, { name: b.symbol, color: "var(--series-2)" }]} height={220} format={(v) => fmtPct(v, true)} />
        <div className="table-scroll">
        <table className="grid-table compact">
          <thead><tr><th>{b.symbol} en el mes</th><th>Meses</th><th>Estrategia media</th><th>% meses positivos</th></tr></thead>
          <tbody>
            {b.regime.map((r) => (
              <tr key={r.regime}><td>{r.regime}</td><td>{r.months}</td><td className={r.avg_strategy_pct >= 0 ? "pos" : "neg"}>{fmtPct(r.avg_strategy_pct, true)}</td><td>{fmtPct(r.positive_pct)}</td></tr>
            ))}
          </tbody>
        </table>
        </div>
      </div>
    </div>
  );
}

function Drawdowns({ a }: { a: AnalysisResponse }) {
  const dd = a.drawdowns;
  return (
    <div className="card">
      <div className="card-head">
        <h3>Peores drawdowns <InfoTip text="Caídas desde un máximo del equity diario hasta que se recupera ese máximo. Duraciones en días hábiles. 'en curso' = aún no recuperado al final del periodo." /></h3>
        <span className="hint">top {dd.length} por profundidad</span>
      </div>
      <div className="card-body">
        <BarChart
          data={dd.map((d, i) => ({ label: `#${i + 1}`, values: [-d.depth_pct], tip: <><b>#{i + 1} · {fmtPct(-d.depth_pct)}</b><div>{d.peak} → {d.valley} → {d.recovery ?? "en curso"}</div><div>{d.days_total} días en total</div></> }))}
          series={[{ name: "Profundidad" }]} height={160} format={(v) => fmtPct(v)}
        />
        <div className="table-scroll">
          <table className="grid-table">
            <thead>
              <tr><th>#</th><th>Profundidad</th><th>$</th><th>Pico</th><th>Valle</th><th>Recuperado</th><th>Días cayendo</th><th>Días recuperando</th><th>Días totales</th></tr>
            </thead>
            <tbody>
              {dd.map((d, i) => (
                <tr key={d.peak}>
                  <td>{i + 1}</td>
                  <td className="neg">{fmtPct(-d.depth_pct)}</td>
                  <td>{fmtUsd(-d.depth_usd, true)}</td>
                  <td>{d.peak}</td><td>{d.valley}</td>
                  <td>{d.recovery ?? <span className="pill">en curso</span>}</td>
                  <td>{d.days_to_valley}</td><td>{d.days_to_recover ?? "—"}</td><td>{d.days_total}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
