// Cliente de la API de backtest (FastAPI). En dev, Vite redirige /api a la API; en Docker, nginx.
const BASE = (import.meta.env.VITE_API_URL as string | undefined) ?? "/api";

export type Row = Record<string, unknown>;

export interface Combination {
  family: string;            // small_caps | futures | ... (carpeta strategies/<familia>/results)
  strategy: string;
  params: string;
  gap?: number;
  risk?: number;
  target?: number | null;
  timeframe: string;
  stops: "touch" | "intrabar";
  periods: string[];
}

export interface Catalog {
  combinations: Combination[];
  sizings: string[];
  stat_sections: Record<string, string[]>;
}

export interface DailyPoint {
  date: string;
  equity: number;
  drawdown_pct: number;
  close?: number;
}

export interface Page {
  total: number;
  offset: number;
  limit: number;
  rows: Row[];
}

export interface EquityResponse {
  strategy: string;
  params: string;
  timeframe: string;
  period: string;
  account: string;
  start: string;
  end: string;
  stats: Row;
  daily: DailyPoint[];
  benchmark?: { symbol: string; shares: number; entry_price: number; entry_date: string; stats: Row; daily: DailyPoint[] };
  benchmark_error?: string;
  comparison?: Row;
  trades?: Page;
}

export interface Bar {
  window_start: string;
  window_end: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface BarsResponse {
  ticker: string;
  date: string;
  timeframe: string;
  bars: Bar[];
  trades?: Row[];
}

/** Parámetros que el usuario controla desde el panel. */
export interface Params {
  strategy: string;
  params: string;
  timeframe: string;
  stops: string;
  period: string;
  initial_equity: number;
  risk_mode: "pct" | "usd";
  risk_value: number;
  sizing: string;
  commission_per_share: number;
  commission_min: number;
  commission_max_pct: number;
  date_from: string;
  date_to: string;
  benchmark: string;
  /** filtros de universo (vacío = sin filtro): precio de entrada ($) y gap de entrada (%) */
  price_min: string;
  price_max: string;
  gap_min: string;
  gap_max: string;
}

/** Parámetros de cuenta y filtros comunes a /equity, /analysis y /portfolio. */
function simQuery(p: Params): Record<string, unknown> {
  return {
    period: p.period,
    initial_equity: p.initial_equity,
    [p.risk_mode === "pct" ? "risk_pct" : "risk_usd"]: p.risk_value,
    sizing: p.sizing,
    commission_per_share: p.commission_per_share,
    commission_min: p.commission_min,
    commission_max_pct: p.commission_max_pct,
    date_from: p.date_from,
    date_to: p.date_to,
    price_min: p.price_min,
    price_max: p.price_max,
    gap_min: p.gap_min,
    gap_max: p.gap_max,
  };
}

/** combo "strategy|params|timeframe|stops" (identifica una estrategia en /portfolio). */
export const comboKey = (c: { strategy: string; params: string; timeframe: string; stops: string }) =>
  `${c.strategy}|${c.params}|${c.timeframe}|${c.stops}`;

// ------------------------------------------------------------------ /analysis

export interface PeriodRow {
  year: number;
  month?: number;
  start_equity: number;
  end_equity: number;
  pnl_usd: number;
  return_pct: number;
  trades: number;
  days: number;
  green_days: number;
  red_days: number;
  best_day_pct: number | null;
  worst_day_pct: number | null;
  win_rate: number | null;
}

export interface DayRow {
  date: string;
  equity: number;
  pnl_usd: number;
  return_pct: number;
  trades: number;
}

/** Métricas de un grupo de trades (desglose o ticker). */
export interface GroupRow {
  key?: number;
  label: string;
  trades: number;
  win_rate: number | null;
  net_pnl_usd: number;
  avg_pnl_usd: number | null;
  profit_factor: number | null;
  avg_r: number | null;
  total_r: number | null;
  avg_ret_prct: number | null;
  pct_stop_loss: number | null;
}

export interface HistBin {
  from: number;
  to: number;
  count: number;
  open_low?: boolean;
  open_high?: boolean;
}

export interface DrawdownRow {
  peak: string;
  valley: string;
  recovery: string | null;
  depth_pct: number;
  depth_usd: number;
  days_to_valley: number;
  days_to_recover: number | null;
  days_total: number;
}

export interface RollingRow {
  date: string;
  sharpe: number | null;
  return_pct: number | null;
  bench_return_pct: number | null;
  correlation: number | null;
  beta: number | null;
}

export interface SeasonRow {
  month: number;
  label: string;
  avg_return_pct: number;
  median_return_pct: number;
  positive_pct: number;
  years: number;
  pnl_usd: number;
}

export interface RegimeRow {
  regime: string;
  months: number;
  avg_strategy_pct: number;
  avg_benchmark_pct: number;
  positive_pct: number;
}

export interface AnalysisResponse {
  start: string;
  end: string;
  window: number;
  calendar: { daily: DayRow[]; monthly: PeriodRow[]; yearly: PeriodRow[] };
  seasonality: SeasonRow[];
  breakdown: Record<string, GroupRow[]>;
  top_tickers: { best: GroupRow[]; worst: GroupRow[] };
  concentration: Row;
  r_histogram: HistBin[];
  return_histogram: HistBin[];
  drawdowns: DrawdownRow[];
  rolling: RollingRow[];
  benchmark_error?: string | null;
  benchmark: null | {
    symbol: string;
    stats: Row;
    monthly: { year: number; month: number; return_pct: number }[];
    yearly: { year: number; return_pct: number }[];
    comparison: Row;
    scatter: { date: string; s: number; b: number }[];
    regime: RegimeRow[];
  };
}

// ------------------------------------------------------------------ /portfolio

export interface PortfolioDaily {
  date: string;
  equity: number;
  return_pct: number;
  drawdown_pct?: number;
}

export interface PortfolioResponse {
  start: string;
  end: string;
  allocation: "split" | "full";
  capital_per_strategy: number;
  items: { key: string; stats: Row; daily: PortfolioDaily[] }[];
  combined: { stats: Row; daily: PortfolioDaily[]; monthly: PeriodRow[] };
  benchmark: null | { symbol: string; stats: Row; daily: PortfolioDaily[] };
  benchmark_error?: string | null;
  correlation: { names: string[]; matrix: (number | null)[][] };
}

export class ApiError extends Error {}

async function get<T>(path: string, query: Record<string, unknown> = {}, signal?: AbortSignal): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === "") continue;
    if (Array.isArray(v)) v.forEach((x) => qs.append(k, String(x)));
    else qs.append(k, String(v));
  }
  const res = await fetch(`${BASE}${path}${qs.size ? `?${qs}` : ""}`, { signal });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* respuesta sin JSON */
    }
    throw new ApiError(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  catalog: (signal?: AbortSignal) => get<Catalog>("/catalog", {}, signal),

  equity: (p: Params, extra: Record<string, unknown> = {}, signal?: AbortSignal) =>
    get<EquityResponse>("/equity", { strategy: p.strategy, params: p.params, timeframe: p.timeframe, stops: p.stops, ...simQuery(p), ...extra }, signal),

  analysis: (p: Params, window: number, signal?: AbortSignal) =>
    get<AnalysisResponse>("/analysis", { strategy: p.strategy, params: p.params, timeframe: p.timeframe, stops: p.stops, ...simQuery(p), benchmark: p.benchmark, window }, signal),

  portfolio: (p: Params, combos: string[], allocation: "split" | "full", signal?: AbortSignal) =>
    get<PortfolioResponse>("/portfolio", { ...simQuery(p), benchmark: p.benchmark, combo: combos, allocation }, signal),

  bars: (q: { ticker: string; date: string; timeframe: string; strategy: string; params: string; stops: string; trades_timeframe?: string }, signal?: AbortSignal) =>
    get<BarsResponse>("/bars", q, signal),
};
