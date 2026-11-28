import { useEffect, useMemo, useState } from "react";
import { api, comboKey, type AnalysisResponse, type Catalog, type EquityResponse, type Params, type Row } from "./api";
import { useTheme } from "./theme";
import { ParamsPanel } from "./components/ParamsPanel";
import { EquityChart } from "./components/EquityChart";
import { Comparison, Kpis, StatsPanel } from "./components/Panels";
import { TradesTable, rowKey } from "./components/TradesTable";
import { TradeChart } from "./components/TradeChart";
import { CalendarTab } from "./components/CalendarTab";
import { BreakdownTab } from "./components/BreakdownTab";
import { RiskTab } from "./components/RiskTab";
import { CompareTab } from "./components/CompareTab";

type Tab = "summary" | "calendar" | "breakdown" | "risk" | "compare" | "trades";
const TABS: { id: Tab; label: string }[] = [
  { id: "summary", label: "Resumen" },
  { id: "calendar", label: "Calendario" },
  { id: "breakdown", label: "Desglose" },
  { id: "risk", label: "Riesgo y mercado" },
  { id: "compare", label: "Comparar" },
  { id: "trades", label: "Trades" },
];
const ANALYSIS_TABS = new Set<Tab>(["calendar", "breakdown", "risk"]);

const DEFAULTS: Params = {
  strategy: "", params: "", timeframe: "15min", stops: "touch", period: "HOLDOUT",
  initial_equity: 25000, risk_mode: "pct", risk_value: 1, sizing: "fixed",
  commission_per_share: 0.005, commission_min: 1, commission_max_pct: 1,
  date_from: "", date_to: "", benchmark: "SPY",
  price_min: "", price_max: "", gap_min: "", gap_max: "",
};
const NUM_KEYS = new Set(["initial_equity", "risk_value", "commission_per_share", "commission_min", "commission_max_pct"]);

/** Los parámetros viven en el hash de la URL: se puede guardar o compartir una vista. */
function fromHash(): Partial<Params> {
  const q = new URLSearchParams(location.hash.slice(1));
  const out: Record<string, unknown> = {};
  q.forEach((v, k) => {
    if (k in DEFAULTS) out[k] = NUM_KEYS.has(k) ? Number(v) : v;
  });
  return out as Partial<Params>;
}

function tabFromHash(): Tab {
  const t = new URLSearchParams(location.hash.slice(1)).get("tab");
  return TABS.some((x) => x.id === t) ? (t as Tab) : "summary";
}

function useDebounced<T>(v: T, ms: number): T {
  const [d, setD] = useState(v);
  useEffect(() => {
    const id = setTimeout(() => setD(v), ms);
    return () => clearTimeout(id);
  }, [v, ms]);
  return d;
}

export default function App() {
  const [theme, toggleTheme] = useTheme();
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [params, setParams] = useState<Params>({ ...DEFAULTS, ...fromHash() });
  const [result, setResult] = useState<EquityResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<Row | null>(null);
  const debounced = useDebounced(params, 350);
  const [tab, setTab] = useState<Tab>(tabFromHash);
  const [window_, setWindow] = useState(63);
  const [analysis, setAnalysis] = useState<{ key: string; data: AnalysisResponse } | null>(null);
  const [analysisError, setAnalysisError] = useState<string | null>(null);
  const [compareSel, setCompareSel] = useState<string[] | null>(null);

  useEffect(() => {
    api.catalog().then((c) => {
      setCatalog(c);
      setCompareSel((s) => s ?? c.combinations.filter((x) => x.stops === "touch").slice(0, 8).map(comboKey));
      setParams((p) => {
        const valid = c.combinations.find((x) => x.strategy === p.strategy && x.params === p.params && x.timeframe === p.timeframe && x.stops === p.stops);
        const combo = valid ?? c.combinations.find((x) => x.strategy.startsWith("vertical_spike") && x.stops === "touch") ?? c.combinations[0];
        if (!combo) return p;
        const period = combo.periods.includes(p.period) ? p.period : combo.periods.includes("HOLDOUT") ? "HOLDOUT" : combo.periods[0];
        return { ...p, strategy: combo.strategy, params: combo.params, timeframe: combo.timeframe, stops: combo.stops, period };
      });
    }).catch((e) => setCatalogError(String(e.message ?? e)));
  }, []);

  useEffect(() => {
    const q = new URLSearchParams();
    Object.entries(debounced).forEach(([k, v]) => v !== "" && q.set(k, String(v)));
    if (tab !== "summary") q.set("tab", tab);
    history.replaceState(null, "", `#${q}`);
  }, [debounced, tab]);

  const ready = Boolean(catalog && debounced.strategy && debounced.params && debounced.period);
  useEffect(() => {
    if (!ready) return;
    const ac = new AbortController();
    setLoading(true);
    api
      .equity(debounced, { include_curve: false, benchmark: debounced.benchmark }, ac.signal)
      .then((r) => { setResult(r); setError(null); })
      .catch((e) => !ac.signal.aborted && setError(String(e.message ?? e)))
      .finally(() => !ac.signal.aborted && setLoading(false));
    return () => ac.abort();
  }, [debounced, ready]);

  // el análisis profundo solo se pide al abrir una pestaña que lo usa (y se reutiliza entre ellas)
  const analysisKey = JSON.stringify([debounced, window_]);
  const needAnalysis = ready && ANALYSIS_TABS.has(tab) && analysis?.key !== analysisKey;
  useEffect(() => {
    if (!needAnalysis) return;
    const ac = new AbortController();
    setLoading(true);
    api
      .analysis(debounced, window_, ac.signal)
      .then((r) => { setAnalysis({ key: analysisKey, data: r }); setAnalysisError(null); })
      .catch((e) => !ac.signal.aborted && setAnalysisError(String(e.message ?? e)))
      .finally(() => !ac.signal.aborted && setLoading(false));
    return () => ac.abort();
  }, [needAnalysis, analysisKey, debounced, window_]);
  const a = analysis?.data;
  const stale = analysis?.key !== analysisKey;

  const tableParams = useMemo(() => debounced, [debounced]);
  const title = params.strategy.replace(/_py_broker$/, "").replace(/_/g, " ");

  return (
    <div className="app">
      {loading && <div className="loading-bar" />}
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-logo" aria-hidden>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M3 17l6-6 4 4 8-8" /><path d="M15 7h6v6" /></svg>
          </div>
          <div>
            <h1>Strategy Backtest</h1>
            <p>pybroker · análisis de estrategias</p>
          </div>
        </div>
        {catalogError && <div className="banner">No se pudo conectar con la API: {catalogError}</div>}
        {catalog ? <ParamsPanel catalog={catalog} value={params} onChange={setParams} /> : !catalogError && <div className="skeleton" style={{ height: 400 }} />}
        <button className="btn" onClick={() => setParams({ ...DEFAULTS, strategy: params.strategy, params: params.params, timeframe: params.timeframe, stops: params.stops, period: params.period, price_min: params.price_min, price_max: params.price_max, gap_min: params.gap_min, gap_max: params.gap_max })}>
          Restablecer cuenta
        </button>
      </aside>

      <main className="main">
        <div className="topbar">
          <div>
            <h2 style={{ textTransform: "capitalize" }}>{title || "Cargando…"}</h2>
            <div className="sub">
              {params.params} · {params.timeframe} · {params.period.replace(/_/g, " ")}
              {result && <> · {result.start} → {result.end}</>}
            </div>
          </div>
          <div className="topbar-actions">
            <button className="btn icon" onClick={toggleTheme} aria-label={theme === "dark" ? "Modo claro" : "Modo oscuro"} title={theme === "dark" ? "Modo claro" : "Modo oscuro"}>
              {theme === "dark" ? "☀" : "☾"}
            </button>
          </div>
        </div>

        <nav className="tabs" role="tablist" aria-label="Secciones">
          {TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={tab === t.id} className={tab === t.id ? "on" : ""} onClick={() => setTab(t.id)}>{t.label}</button>
          ))}
        </nav>

        {result && !result.stats.signals && (params.price_min || params.price_max || params.gap_min || params.gap_max) && (
          <div className="banner" role="status">
            Los filtros del panel dejan fuera todos los trades de esta estrategia
            ({[params.price_min && `precio ≥ ${params.price_min} $`, params.price_max && `precio ≤ ${params.price_max} $`,
              params.gap_min && `gap ≥ ${params.gap_min} %`, params.gap_max && `gap ≤ ${params.gap_max} %`].filter(Boolean).join(", ")}).{" "}
            <button className="btn ghost" onClick={() => setParams({ ...params, price_min: "", price_max: "", gap_min: "", gap_max: "" })}>Quitar filtros</button>
          </div>
        )}

        {tab === "summary" && (
          <>
            {error && <div className="banner">{error}</div>}
            {!result && !error && <div className="skeleton" style={{ height: 520 }} />}
            {result && (
              <>
                <Kpis r={result} />
                <EquityChart strategy={result.daily} benchmark={result.benchmark?.daily} benchmarkLabel={result.benchmark?.symbol} theme={theme} />
                <div className="grid-2">
                  <Comparison r={result} />
                  {catalog && <StatsPanel title="Rendimiento y riesgo" stats={result.stats} sections={{ "Rendimiento": catalog.stat_sections["Rendimiento"] ?? [], "Riesgo": catalog.stat_sections["Riesgo"] ?? [] }} />}
                </div>
                {catalog && <StatsPanel title="Cuenta, ejecución y trades" stats={result.stats} sections={Object.fromEntries(Object.entries(catalog.stat_sections).filter(([k]) => k !== "Rendimiento" && k !== "Riesgo"))} />}
              </>
            )}
          </>
        )}

        {ANALYSIS_TABS.has(tab) && (
          <>
            {analysisError && <div className="banner">{analysisError}</div>}
            {!a && !analysisError && <div className="skeleton" style={{ height: 520 }} />}
            {a && (
              <div className="tab-body" style={{ opacity: stale ? 0.6 : 1 }}>
                {tab === "calendar" && <CalendarTab a={a} />}
                {tab === "breakdown" && <BreakdownTab a={a} />}
                {tab === "risk" && <RiskTab a={a} theme={theme} window={window_} onWindow={setWindow} />}
              </div>
            )}
          </>
        )}

        {tab === "compare" && catalog && compareSel && (
          <CompareTab catalog={catalog} params={debounced} theme={theme} selected={compareSel} onSelected={setCompareSel} />
        )}

        {tab === "trades" && ready && <TradesTable params={tableParams} onSelect={setSelected} selectedKey={selected ? rowKey(selected) : undefined} />}
      </main>

      {selected && (
        <TradeChart
          trade={selected}
          strategy={debounced.strategy}
          params={debounced.params}
          stops={debounced.stops}
          timeframe={debounced.timeframe}
          theme={theme}
          onClose={() => setSelected(null)}
        />
      )}
    </div>
  );
}
