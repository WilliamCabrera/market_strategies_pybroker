import { useEffect, useMemo, useState } from "react";
import { api, comboKey, type Catalog, type Params, type PortfolioResponse } from "../api";
import { fmtAuto, fmtNum, fmtPct, fmtUsd } from "../format";
import { STAT_HELP, STAT_LABEL } from "../glossary";
import type { Theme } from "../theme";
import { Segmented, divColor, divInk, useTip } from "./charts";
import { InfoTip } from "./InfoTip";
import { TimeLines, type TimeLine } from "./TimeLines";

interface Props {
  catalog: Catalog;
  params: Params;
  theme: Theme;
  selected: string[];
  onSelected: (s: string[]) => void;
}

export const comboLabel = (key: string) => {
  const [s, p, tf, st] = key.split("|");
  return `${s.replace(/_py_broker$/, "").replace(/_/g, " ")} · ${p}${tf && tf !== "15min" ? ` · ${tf}` : ""}${st && st !== "touch" ? ` · ${st}` : ""}`;
};

const ROWS = [
  "final_equity", "net_pnl_usd", "total_return_pct", "cagr_pct", "max_drawdown_pct", "annual_volatility_pct",
  "sharpe", "sortino", "calmar", "positive_months_pct", "best_month_pct", "worst_month_pct", "trades",
  "win_rate", "profit_factor", "avg_r", "expectancy_usd",
];

/** Varias estrategias con la misma cuenta, su cartera combinada y el buy & hold. */
export function CompareTab({ catalog, params, theme, selected, onSelected }: Props) {
  const [allocation, setAllocation] = useState<"split" | "full">("split");
  const [view, setView] = useState<"return" | "equity" | "drawdown">("return");
  const [data, setData] = useState<PortfolioResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const all = catalog.combinations.map(comboKey);
  const colorOf = (key: string) => `var(--cat-${(all.indexOf(key) % 8) + 1})`;

  useEffect(() => {
    if (!selected.length) { setData(null); return; }
    const ac = new AbortController();
    setLoading(true);
    const id = setTimeout(() => {
      api.portfolio(params, selected, allocation, ac.signal)
        .then((r) => { setData(r); setError(null); })
        .catch((e) => !ac.signal.aborted && setError(String(e.message ?? e)))
        .finally(() => !ac.signal.aborted && setLoading(false));
    }, 200);
    return () => { clearTimeout(id); ac.abort(); };
  }, [params, selected, allocation]);

  const toggle = (k: string) => onSelected(selected.includes(k) ? selected.filter((x) => x !== k) : [...selected, k].sort((x, y) => all.indexOf(x) - all.indexOf(y)));

  const lines: TimeLine[] = useMemo(() => {
    if (!data) return [];
    const dd = (d: { date: string; equity: number }[]) => {
      let peak = -Infinity;
      return d.map((x) => { peak = Math.max(peak, x.equity); return { date: x.date, value: (x.equity / peak - 1) * 100 }; });
    };
    const val = (d: { date: string; equity: number; return_pct: number }[]) =>
      view === "drawdown" ? dd(d) : d.map((x) => ({ date: x.date, value: view === "equity" ? x.equity : x.return_pct }));
    const out: TimeLine[] = data.items.map((i) => ({ name: comboLabel(i.key), color: colorOf(i.key), data: val(i.daily) }));
    if (data.items.length > 1 && view !== "equity") out.push({ name: "Cartera", color: "var(--text-primary)", width: 3, data: val(data.combined.daily) });
    if (data.items.length > 1 && view === "equity") out.push({ name: "Cartera (suma)", color: "var(--text-primary)", width: 3, data: val(data.combined.daily) });
    if (data.benchmark) out.push({ name: `B&H ${data.benchmark.symbol}`, color: "var(--text-muted)", dashed: true, data: val(data.benchmark.daily) });
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data, view]);

  const cols = data ? [
    ...data.items.map((i) => ({ name: comboLabel(i.key), color: colorOf(i.key), stats: i.stats })),
    ...(data.items.length > 1 ? [{ name: "Cartera", color: "var(--text-primary)", stats: data.combined.stats }] : []),
    ...(data.benchmark ? [{ name: `B&H ${data.benchmark.symbol}`, color: "var(--text-muted)", stats: data.benchmark.stats }] : []),
  ] : [];

  return (
    <>
      <div className="card">
        <div className="card-head">
          <h3>Comparar estrategias <InfoTip text="Cada estrategia se simula con los parámetros de cuenta del panel (riesgo, sizing, comisiones, filtros, periodo) en su propia subcuenta. Las subcuentas no comparten buying power. La cartera es la suma diaria de todas." /></h3>
          <div className="toolbar">
            <span className="hint">Capital</span>
            <Segmented label="Reparto del capital" value={allocation} onChange={setAllocation} options={[{ value: "split", label: "repartido" }, { value: "full", label: "completo c/u" }]} />
            <InfoTip text="repartido: el capital inicial se divide a partes iguales (cartera real con ese capital). completo c/u: cada estrategia arranca con todo el capital, para compararlas una a una; la cartera entonces suma N veces el capital." />
          </div>
        </div>
        <div className="card-body">
          <div className="combo-list" role="group" aria-label="Estrategias">
            {all.map((k) => (
              <label key={k} className={`combo ${selected.includes(k) ? "on" : ""}`}>
                <input type="checkbox" checked={selected.includes(k)} onChange={() => toggle(k)} />
                <span className="swatch" style={{ background: colorOf(k) }} />
                {comboLabel(k)}
              </label>
            ))}
          </div>
          {data && <p className="muted small" style={{ margin: "10px 0 0" }}>{data.start} → {data.end} · {fmtUsd(data.capital_per_strategy, true)} por estrategia · periodo {params.period.replace(/_/g, " ")}</p>}
        </div>
      </div>

      {error && <div className="banner">{error}</div>}
      {!selected.length && <div className="banner">Elige al menos una estrategia.</div>}
      {selected.length > 0 && !data && !error && <div className="skeleton" style={{ height: 420 }} />}

      {data && (
        <div style={{ opacity: loading ? 0.6 : 1, display: "flex", flexDirection: "column", gap: 18 }}>
          <div className="card">
            <div className="card-head">
              <h3>Curvas</h3>
              <Segmented label="Vista" value={view} onChange={setView} options={[{ value: "return", label: "Retorno %" }, { value: "equity", label: "Equity $" }, { value: "drawdown", label: "Drawdown" }]} />
            </div>
            <div className="card-body">
              <TimeLines lines={lines} theme={theme} height={360} format={view === "equity" ? (v) => fmtUsd(v, true) : (v) => fmtPct(v, view === "return")} refs={view === "equity" ? [] : [0]} />
            </div>
          </div>

          <div className="card">
            <div className="card-head"><h3>Stats lado a lado</h3><span className="hint">la mejor de cada fila en negrita</span></div>
            <div className="card-body">
              <div className="table-scroll">
                <table className="grid-table">
                  <thead>
                    <tr>
                      <th>Métrica</th>
                      {cols.map((c) => {
                        const [name, ...rest] = c.name.split(" · ");
                        return (
                          <th key={c.name} className="wrap">
                            <span className="th-swatch" style={{ background: c.color }} />{name}
                            {rest.length > 0 && <div className="th-sub">{rest.join(" · ")}</div>}
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                  <tbody>
                    {ROWS.map((k) => {
                      const nums = cols.map((c) => c.stats[k]).map((v) => (typeof v === "number" ? v : null));
                      const lowerBetter = k === "max_drawdown_pct" || k === "annual_volatility_pct";
                      const valid = nums.filter((v): v is number => v !== null);
                      const best = valid.length > 1 && k !== "trades" ? (lowerBetter ? Math.min(...valid) : Math.max(...valid)) : null;
                      return (
                        <tr key={k}>
                          <td><span style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>{STAT_LABEL[k] ?? k}<InfoTip title={k} text={STAT_HELP[k]} /></span></td>
                          {cols.map((c, i) => (
                            <td key={c.name} style={{ fontWeight: best !== null && nums[i] === best ? 650 : undefined }}>
                              {k === "max_drawdown_pct" && nums[i] !== null ? fmtPct(-nums[i]!) : fmtAuto(k, c.stats[k])}
                            </td>
                          ))}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </div>

          <CorrMatrix data={data} />
        </div>
      )}
    </>
  );
}

function CorrMatrix({ data }: { data: PortfolioResponse }) {
  const { show, hide, node } = useTip();
  const { names, matrix } = data.correlation;
  const label = (n: string) => (n.includes("|") ? comboLabel(n) : n);
  if (names.length < 2) return null;
  return (
    <div className="card">
      <div className="card-head">
        <h3>Correlación de retornos diarios <InfoTip text="1 = se mueven igual, 0 = independientes, −1 = opuestas. Estrategias poco correlacionadas entre sí suavizan la curva de la cartera (menos drawdown con el mismo retorno)." /></h3>
      </div>
      <div className="card-body">
        <div className="table-scroll">
          <table className="heat corr">
            <thead><tr><th />{names.map((n) => <th key={n} title={label(n)}>{label(n)}</th>)}</tr></thead>
            <tbody>
              {names.map((r, i) => (
                <tr key={r}>
                  <th>{label(r)}</th>
                  {names.map((c, j) => {
                    const v = matrix[i][j];
                    return (
                      <td
                        key={c} style={{ background: i === j ? "var(--surface-2)" : divColor(v, 1), color: i === j ? "var(--text-muted)" : divInk(v, 1) }}
                        onMouseMove={(e) => show(e, <><b>{label(r)}</b><div>vs {label(c)}</div><div>correlación {fmtNum(v)}</div></>)} onMouseLeave={hide}
                      >
                        {v === null ? "—" : v.toFixed(2)}
                      </td>
                    );
                  })}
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
