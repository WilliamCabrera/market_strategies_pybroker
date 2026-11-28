import { useState } from "react";
import type { AnalysisResponse, GroupRow } from "../api";
import { fmtNum, fmtPct, fmtUsd } from "../format";
import { BarChart, Segmented } from "./charts";
import { InfoTip } from "./InfoTip";

const DIMS: { key: string; label: string; help: string }[] = [
  { key: "hour", label: "Hora de entrada", help: "Hora (NY) de la vela de entrada. Las de antes de las 9:30 son premarket." },
  { key: "session", label: "Sesión", help: "premarket (04:00–09:30), regular (09:30–16:00) o after hours." },
  { key: "weekday", label: "Día de la semana", help: "Día de la semana de la entrada." },
  { key: "month_of_year", label: "Mes", help: "Mes del año de la entrada (todos los años juntos)." },
  { key: "price", label: "Precio", help: "Precio de entrada ($)." },
  { key: "gap", label: "Gap", help: "Gap de la entrada respecto al cierre del día anterior (%)." },
  { key: "volume", label: "Volumen", help: "Volumen acumulado del día hasta la entrada (acciones). Aproxima la liquidez." },
  { key: "exit_reason", label: "Salida", help: "Cómo terminó el trade. Es un resultado, no se conoce al entrar." },
];

type Metric = "net_pnl_usd" | "total_r" | "avg_r" | "avg_ret_prct" | "win_rate" | "profit_factor" | "trades";
const METRICS: { value: Metric; label: string; fmt: (v: number) => string; help: string }[] = [
  { value: "net_pnl_usd", label: "P&L $", fmt: (v) => fmtUsd(v, true), help: "P&L neto en $ (depende del sizing: con compound pesan más los trades recientes)." },
  { value: "total_r", label: "R total", fmt: (v) => `${fmtNum(v)}R`, help: "Suma de R: P&L / riesgo inicial. No depende del tamaño de la cuenta." },
  { value: "avg_r", label: "R medio", fmt: (v) => `${fmtNum(v)}R`, help: "Expectativa por trade en R." },
  { value: "avg_ret_prct", label: "Ret. %", fmt: (v) => fmtPct(v, true), help: "Retorno medio por acción (% sobre la entrada)." },
  { value: "win_rate", label: "Win rate", fmt: (v) => fmtPct(v), help: "% de trades con P&L > 0." },
  { value: "profit_factor", label: "PF", fmt: (v) => fmtNum(v), help: "Ganancias brutas / pérdidas brutas." },
  { value: "trades", label: "Trades", fmt: (v) => fmtNum(v), help: "Número de trades ejecutados." },
];

/** Dónde gana y dónde pierde la estrategia. */
export function BreakdownTab({ a }: { a: AnalysisResponse }) {
  return (
    <>
      <Breakdown a={a} />
      <div className="grid-2">
        <RDistribution a={a} />
        <Concentration a={a} />
      </div>
      <Tickers a={a} />
    </>
  );
}

function Breakdown({ a }: { a: AnalysisResponse }) {
  const [dim, setDim] = useState("hour");
  const [metric, setMetric] = useState<Metric>("total_r");
  const rows = a.breakdown[dim] ?? [];
  const m = METRICS.find((x) => x.value === metric)!;
  const signed = !["win_rate", "trades", "profit_factor"].includes(metric);
  const data = rows.map((r) => ({
    label: r.label,
    values: [(r[metric] as number | null) ?? null],
    tip: <GroupTip r={r} />,
  }));
  const d = DIMS.find((x) => x.key === dim)!;
  return (
    <div className="card">
      <div className="card-head">
        <h3>Desglose de trades <InfoTip text="Métricas de los trades ejecutados agrupados por una dimensión. R y Ret. % no dependen del tamaño de la cuenta, mejor para comparar grupos; P&L $ sí." /></h3>
        <Segmented label="Métrica" value={metric} onChange={setMetric} options={METRICS.map((x) => ({ value: x.value, label: x.label }))} />
      </div>
      <div className="card-body">
        <div className="chips" role="group" aria-label="Dimensión" style={{ marginBottom: 12 }}>
          {DIMS.map((x) => <button key={x.key} className={`chip ${dim === x.key ? "on" : ""}`} onClick={() => setDim(x.key)}>{x.label}</button>)}
        </div>
        <p className="muted small" style={{ margin: "0 0 8px" }}>{d.help} · {m.help}</p>
        <BarChart data={data} series={[signed ? { name: m.label } : { name: m.label, color: "var(--series-1)" }]} height={240} showValues format={m.fmt} />
        <GroupTable rows={rows} first={d.label} />
      </div>
    </div>
  );
}

function GroupTip({ r }: { r: GroupRow }) {
  return (
    <>
      <b>{r.label}</b>
      <div>{r.trades} trades · win rate {fmtPct(r.win_rate)} · PF {fmtNum(r.profit_factor)}</div>
      <div>P&L {fmtUsd(r.net_pnl_usd, true)} · {fmtNum(r.total_r)}R ({fmtNum(r.avg_r)}R/trade)</div>
      <div>Ret. medio {fmtPct(r.avg_ret_prct, true)} · stop {fmtPct(r.pct_stop_loss)}</div>
    </>
  );
}

function GroupTable({ rows, first, share = true }: { rows: GroupRow[]; first: string; share?: boolean }) {
  const total = rows.reduce((s, r) => s + r.trades, 0);
  return (
    <div className="table-scroll">
      <table className="grid-table">
        <thead>
          <tr>
            <th>{first}</th><th>Trades</th>{share && <th>% trades</th>}<th>Win rate</th><th>PF</th><th>R medio</th><th>R total</th>
            <th>Ret. % medio</th><th>P&L $</th><th>P&L medio</th><th>% stop</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.label}>
              <td>{r.label}</td>
              <td>{r.trades.toLocaleString("en-US")}</td>
              {share && <td>{fmtPct((r.trades / (total || 1)) * 100)}</td>}
              <td>{fmtPct(r.win_rate)}</td>
              <td className={(r.profit_factor ?? 1) >= 1 ? "pos" : "neg"}>{fmtNum(r.profit_factor)}</td>
              <td className={(r.avg_r ?? 0) >= 0 ? "pos" : "neg"}>{fmtNum(r.avg_r)}</td>
              <td className={(r.total_r ?? 0) >= 0 ? "pos" : "neg"}>{fmtNum(r.total_r)}</td>
              <td>{fmtPct(r.avg_ret_prct, true)}</td>
              <td className={r.net_pnl_usd >= 0 ? "pos" : "neg"}>{fmtUsd(r.net_pnl_usd, true)}</td>
              <td>{fmtUsd(r.avg_pnl_usd)}</td>
              <td>{fmtPct(r.pct_stop_loss)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RDistribution({ a }: { a: AnalysisResponse }) {
  const bins = a.r_histogram;
  const total = bins.reduce((s, b) => s + b.count, 0);
  const data = bins.map((b) => {
    const label = b.open_low ? `≤${fmtNum(b.to)}` : b.open_high ? `≥${fmtNum(b.from)}` : fmtNum(b.from);
    return {
      label,
      values: [b.count * ((b.from + b.to) / 2 >= 0 ? 1 : -1)],
      tip: <><b>{b.open_low ? `≤ ${fmtNum(b.to)}R` : b.open_high ? `≥ ${fmtNum(b.from)}R` : `${fmtNum(b.from)}R a ${fmtNum(b.to)}R`}</b><div>{b.count} trades ({fmtPct((b.count / (total || 1)) * 100)})</div></>,
    };
  });
  return (
    <div className="card">
      <div className="card-head">
        <h3>Distribución de R <InfoTip text="R = P&L neto / riesgo inicial del trade. −1R = salió en el stop. < −1R = el precio saltó el stop (gap) o comisiones. Barras hacia abajo = trades perdedores (la altura es el nº de trades)." /></h3>
        <span className="hint">{total.toLocaleString("en-US")} trades · cubos de 0.25R</span>
      </div>
      <div className="card-body"><BarChart data={data} series={[{ name: "Trades" }]} height={240} format={(v) => fmtNum(Math.abs(v))} /></div>
    </div>
  );
}

function Concentration({ a }: { a: AnalysisResponse }) {
  const c = a.concentration as Record<string, number>;
  if (!c || !c.trades) return <div className="card"><div className="card-head"><h3>Concentración</h3></div><div className="card-body muted">Sin P&L.</div></div>;
  const items = [
    { k: "top1pct_trades_share_pct", label: "Mejor 1 % de los trades" },
    { k: "top5pct_trades_share_pct", label: "Mejor 5 % de los trades" },
    { k: "top10pct_trades_share_pct", label: "Mejor 10 % de los trades" },
  ];
  return (
    <div className="card">
      <div className="card-head">
        <h3>Concentración del P&L <InfoTip text="Qué parte del P&L neto total aportan los mejores trades. > 100 % significa que, sin esos trades, el resto pierde dinero: la estrategia depende de pocos ganadores grandes (habitual en estrategias de momentum, pero hay que saberlo)." /></h3>
      </div>
      <div className="card-body">
        <table className="kv">
          <tbody>
            <tr><td>P&L neto total</td><td className="v">{fmtUsd(c.net_pnl_usd)}</td></tr>
            {items.map((i) => (
              <tr key={i.k}>
                <td>{i.label} aporta</td>
                <td className="v">
                  <span className="meter"><span style={{ width: `${Math.min(100, Math.max(0, c[i.k]))}%` }} /></span>
                  {fmtPct(c[i.k])}
                </td>
              </tr>
            ))}
            <tr><td>P&L sin los 10 mejores trades</td><td className={`v ${c.pnl_without_top10_trades_usd >= 0 ? "pos" : "neg"}`}>{fmtUsd(c.pnl_without_top10_trades_usd)}</td></tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Tickers({ a }: { a: AnalysisResponse }) {
  return (
    <div className="card">
      <div className="card-head"><h3>Tickers con más ganancia y más pérdida</h3><span className="hint">suma de todos los trades del ticker en el periodo</span></div>
      <div className="card-body">
        <div className="section-title">Más ganancia</div>
        <GroupTable rows={a.top_tickers.best} first="Ticker" share={false} />
        <div className="section-title" style={{ marginTop: 18 }}>Más pérdida</div>
        <GroupTable rows={a.top_tickers.worst} first="Ticker" share={false} />
      </div>
    </div>
  );
}
