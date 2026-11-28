const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const usd2 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
const num2 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const num4 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 });

const ISO_DT = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(:\d{2}(\.\d+)?)?([+-]\d{2}:\d{2}|Z)?$/;

export function isNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

export function fmtUsd(v: unknown, compact = false): string {
  if (!isNum(v)) return "—";
  if (compact && Math.abs(v) >= 1e6) return `$${num2.format(v / 1e6)}M`;
  if (compact && Math.abs(v) >= 1e4) return `$${num2.format(v / 1e3)}K`;
  return Math.abs(v) >= 1000 ? usd0.format(v) : usd2.format(v);
}

export function fmtPct(v: unknown, signed = false): string {
  if (!isNum(v)) return "—";
  return `${signed && v > 0 ? "+" : ""}${num2.format(v)}%`;
}

export function fmtNum(v: unknown): string {
  if (!isNum(v)) return "—";
  return Math.abs(v) < 1 && v !== 0 ? num4.format(v) : num2.format(v);
}

/** "2024-12-02T05:30:00-05:00" -> "2024-12-02 05:30" (hora de NY tal cual viene). */
export function fmtDateTime(v: unknown): string {
  if (typeof v !== "string") return "—";
  const m = ISO_DT.exec(v);
  return m ? `${m[1]} ${m[2]}` : v;
}

export function isDateTime(v: unknown): boolean {
  return typeof v === "string" && ISO_DT.test(v);
}

/** Hora de reloj de NY del string ISO como segundos "UTC" (lightweight-charts dibuja en UTC). */
export function wallClockSeconds(v: string): number {
  const m = ISO_DT.exec(v);
  if (!m) return Date.parse(v) / 1000;
  const [y, mo, d] = m[1].split("-").map(Number);
  const [h, mi] = m[2].split(":").map(Number);
  return Date.UTC(y, mo - 1, d, h, mi) / 1000;
}

const USD_KEYS = /(_usd$|equity|value|price|^return$|close|^hod$|^lod$|premarket_high$|premarket_low$|pb_pnl|pb_entry|pb_exit|pb_mae|pb_mfe)/;
const PCT_KEYS = /(_pct$|_prct$|^MAE$|^MFE$|^avg_MAE$|^max_MAE$|^avg_MFE$|^max_MFE$|win_rate|gap_percentage|gap_from_prev_day)/;

/** Formato genérico según el nombre de la columna/stat. */
export function fmtAuto(key: string, v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "sí" : "no";
  if (typeof v === "string") return isDateTime(v) ? fmtDateTime(v) : v;
  if (!isNum(v)) return String(v);
  if (key === "volume" || key === "shares" || key === "avg_shares") return num2.format(v);
  if (key === "profit_factor_pct") return fmtNum(v);
  if (PCT_KEYS.test(key) || key.includes("_pct_")) return fmtPct(v);
  if (USD_KEYS.test(key)) return fmtUsd(v);
  return fmtNum(v);
}

/** Signo para colorear (+1 ganancia, −1 pérdida, 0 neutro), solo en métricas de resultado. */
export function tone(key: string, v: unknown): number {
  if (!isNum(v) || v === 0) return 0;
  if (/(pnl|return|ret_prct|r_multiple|cagr|excess|alpha|^return$)/.test(key)) return v > 0 ? 1 : -1;
  return 0;
}
