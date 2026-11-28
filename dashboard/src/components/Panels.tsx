import type { EquityResponse, Row } from "../api";
import { STAT_HELP, STAT_LABEL } from "../glossary";
import { fmtAuto, fmtNum, fmtPct, fmtUsd, isNum, tone } from "../format";
import { InfoTip } from "./InfoTip";

const cls = (key: string, v: unknown) => {
  const t = tone(key, v);
  return t > 0 ? "pos" : t < 0 ? "neg" : "";
};

/** Fila de KPIs principales. */
export function Kpis({ r }: { r: EquityResponse }) {
  const s = r.stats;
  const b = r.benchmark?.stats;
  const items: { key: string; label: string; value: string; sub?: string; c?: string }[] = [
    { key: "final_equity", label: "Equity final", value: fmtUsd(s.final_equity, true), sub: b ? `B&H ${r.benchmark?.symbol}: ${fmtUsd(b.final_equity, true)}` : `desde ${fmtUsd(s.initial_equity, true)}` },
    { key: "total_return_pct", label: "Retorno total", value: fmtPct(s.total_return_pct, true), c: cls("total_return_pct", s.total_return_pct), sub: b ? `B&H ${fmtPct(b.total_return_pct, true)}` : undefined },
    { key: "cagr_pct", label: "CAGR", value: fmtPct(s.cagr_pct, true), c: cls("cagr_pct", s.cagr_pct), sub: b ? `B&H ${fmtPct(b.cagr_pct, true)}` : undefined },
    { key: "max_drawdown_pct", label: "Max drawdown", value: fmtPct(isNum(s.max_drawdown_pct) ? -s.max_drawdown_pct : s.max_drawdown_pct), sub: b ? `B&H ${fmtPct(isNum(b.max_drawdown_pct) ? -b.max_drawdown_pct : null)}` : undefined },
    { key: "sharpe", label: "Sharpe", value: fmtNum(s.sharpe), sub: b ? `B&H ${fmtNum(b.sharpe)}` : `Sortino ${fmtNum(s.sortino)}` },
    { key: "profit_factor", label: "Profit factor", value: fmtNum(s.profit_factor), c: isNum(s.profit_factor) ? (s.profit_factor >= 1 ? "pos" : "neg") : undefined, sub: `por acción ${isNum(s.profit_factor_pct) ? s.profit_factor_pct.toFixed(2) : "—"}` },
    { key: "win_rate", label: "Win rate", value: fmtPct(s.win_rate), sub: `payoff ${fmtNum(s.payoff_ratio)}` },
    { key: "trades", label: "Trades", value: isNum(s.trades) ? s.trades.toLocaleString("en-US") : "—", sub: `${fmtNum(s.skipped_no_bp)} saltados por cash` },
  ];
  return (
    <div className="kpis">
      {items.map((i) => (
        <div className="card kpi" key={i.key}>
          <div className="label">{i.label}<InfoTip title={i.key} text={STAT_HELP[i.key]} /></div>
          <div className={`value ${i.c ?? ""}`}>{i.value}</div>
          {i.sub && <div className="delta">{i.sub}</div>}
        </div>
      ))}
    </div>
  );
}

const COMPARE_KEYS = [
  "final_equity", "net_pnl_usd", "total_return_pct", "cagr_pct", "max_drawdown_pct", "annual_volatility_pct",
  "sharpe", "sortino", "best_day_pct", "worst_day_pct",
];
const RELATION_KEYS = ["excess_return_pct", "alpha_annual_pct", "beta", "correlation", "months_outperformed_pct"];

/** Estrategia vs buy & hold. */
export function Comparison({ r }: { r: EquityResponse }) {
  const b = r.benchmark;
  return (
    <div className="card">
      <div className="card-head">
        <h3>Estrategia vs buy & hold {b?.symbol ?? ""}</h3>
        {b && <span className="hint">{b.shares} acc. compradas al cierre del {b.entry_date} a {fmtUsd(b.entry_price)} · precio sin dividendos</span>}
      </div>
      <div className="card-body">
        {r.benchmark_error && <div className="banner">{r.benchmark_error}</div>}
        {!b && !r.benchmark_error && <div className="muted">Elige un símbolo de buy & hold en el panel para comparar.</div>}
        {b && (
          <>
            <table className="kv">
              <thead><tr><th>Métrica</th><th>Estrategia</th><th>B&H {b.symbol}</th></tr></thead>
              <tbody>
                {COMPARE_KEYS.map((k) => (
                  <tr key={k}>
                    <td><span style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>{STAT_LABEL[k] ?? k}<InfoTip title={k} text={STAT_HELP[k]} /></span></td>
                    <td className={`v ${cls(k, r.stats[k])}`}>{fmtAuto(k, r.stats[k])}</td>
                    <td className={`v ${cls(k, b.stats[k])}`}>{fmtAuto(k, b.stats[k])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="section-title" style={{ marginTop: 16 }}>Relación</div>
            <table className="kv">
              <tbody>
                {RELATION_KEYS.map((k) => (
                  <tr key={k}>
                    <td><span style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>{k}<InfoTip title={k} text={STAT_HELP[k]} /></span></td>
                    <td className={`v ${cls(k, r.comparison?.[k])}`}>{fmtAuto(k, r.comparison?.[k])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </div>
    </div>
  );
}

/** Todas las stats por secciones (las secciones las da la API en /catalog). */
export function StatsPanel({ stats, sections, title }: { stats: Row; sections: Record<string, string[]>; title: string }) {
  return (
    <div className="card">
      <div className="card-head"><h3>{title}</h3><span className="hint">Pasa el ratón por la i para ver la definición</span></div>
      <div className="card-body">
        <div className="sections">
          {Object.entries(sections).map(([title, keys]) => (
            <div key={title}>
              <div className="section-title">{title}</div>
              <table className="kv">
                <tbody>
                  {keys.map((k) => (
                    <tr key={k}>
                      <td><span style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>{k}<InfoTip title={k} text={STAT_HELP[k]} /></span></td>
                      <td className={`v ${cls(k, stats[k])}`}>{k === "yearly_return_pct" ? <Yearly v={stats[k]} /> : fmtAuto(k, stats[k])}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function Yearly({ v }: { v: unknown }) {
  if (typeof v !== "string" || !v) return <>—</>;
  return (
    <span style={{ display: "inline-flex", flexWrap: "wrap", gap: "2px 10px", justifyContent: "flex-end" }}>
      {v.split(" ").map((p) => {
        const [y, r] = p.split(":");
        const n = parseFloat(r);
        return <span key={y}>{y} <span className={n > 0 ? "pos" : n < 0 ? "neg" : ""}>{r}</span></span>;
      })}
    </span>
  );
}
