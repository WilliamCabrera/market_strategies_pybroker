import { useEffect, useMemo, useState } from "react";
import { api, type Page, type Params, type Row } from "../api";
import { COLUMN_HELP } from "../glossary";
import { fmtAuto, tone } from "../format";
import { HoverTip } from "./InfoTip";

// columnas principales primero; el resto en el orden en que llegan de la API
const FIRST = [
  "status", "ticker", "date", "entry_time", "exit_time", "exit_reason", "entry_price", "exit_price",
  "stop_loss_price", "take_profit_price", "shares", "net_pnl_usd", "r_multiple", "ret_prct", "MAE", "MFE",
];
const TEXT_COLS = new Set(["status", "skip_reason", "ticker", "strategy", "side", "exit_reason", "stop_mode", "pb_type", "pb_stop", "date"]);
const PAGE = 50;

interface Props {
  params: Params;
  onSelect: (row: Row) => void;
  selectedKey?: string;
}

export const rowKey = (r: Row) => `${r.ticker}|${r.entry_time}`;

/** Lista de trades con todas las columnas (paginada y ordenada en la API). Click = gráfico del día. */
export function TradesTable({ params, onSelect, selectedKey }: Props) {
  const [page, setPage] = useState(0);
  const [sort, setSort] = useState<{ col: string; desc: boolean }>({ col: "entry_time", desc: false });
  const [ticker, setTicker] = useState("");
  const [status, setStatus] = useState("");
  const [reason, setReason] = useState("");
  const [data, setData] = useState<Page | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => setPage(0), [params, ticker, status, reason, sort]);

  useEffect(() => {
    const ac = new AbortController();
    const id = setTimeout(() => {
      setLoading(true);
      api
        .equity(params, {
          include_trades: true, include_curve: false, benchmark: "",
          trade_ticker: ticker.trim(), trade_status: status, trade_exit_reason: reason,
          sort: sort.col, desc: sort.desc, limit: PAGE, offset: page * PAGE,
        }, ac.signal)
        .then((r) => { setData(r.trades ?? null); setError(null); })
        .catch((e) => !ac.signal.aborted && setError(String(e.message ?? e)))
        .finally(() => !ac.signal.aborted && setLoading(false));
    }, 250);
    return () => { clearTimeout(id); ac.abort(); };
  }, [params, page, sort, ticker, status, reason]);

  const cols = useMemo(() => {
    const keys = data?.rows[0] ? Object.keys(data.rows[0]) : [];
    return [...FIRST.filter((k) => keys.includes(k)), ...keys.filter((k) => !FIRST.includes(k))];
  }, [data]);

  const total = data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE));

  return (
    <div className="card">
      <div className="card-head">
        <h3>Trades <span className="muted" style={{ fontWeight: 450 }}>· {total.toLocaleString("en-US")}</span></h3>
        <div className="toolbar">
          <input className="input" placeholder="Ticker" value={ticker} onChange={(e) => setTicker(e.target.value.toUpperCase())} style={{ width: 100 }} aria-label="Filtrar por ticker" />
          <select className="select" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Estado">
            <option value="">Todos</option>
            <option value="taken">Ejecutados</option>
            <option value="skipped">Saltados</option>
          </select>
          <select className="select" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Motivo de salida">
            <option value="">Cualquier salida</option>
            <option value="stop_loss">stop_loss</option>
            <option value="take_profit">take_profit</option>
            <option value="eod">eod</option>
          </select>
          <span className="hint">Click en una fila para ver el gráfico · pasa el ratón por una columna para ver qué es</span>
        </div>
      </div>
      <div className="card-body" style={{ padding: "12px 0 0" }}>
        {error && <div className="banner" style={{ margin: "0 18px 12px" }}>{error}</div>}
        <div className="table-wrap" style={{ opacity: loading ? 0.6 : 1 }}>
          <table className="trades">
            <thead>
              <tr>
                {cols.map((c) => (
                  <th
                    key={c}
                    className={sort.col === c ? "sorted" : ""}
                    onClick={() => setSort((s) => ({ col: c, desc: s.col === c ? !s.desc : false }))}
                    aria-sort={sort.col === c ? (sort.desc ? "descending" : "ascending") : "none"}
                  >
                    <HoverTip content={<><b>{c}</b>{COLUMN_HELP[c] ?? "Sin descripción."}</>}>
                      <span className="th">
                        {c}
                        {sort.col === c && <span aria-hidden>{sort.desc ? "↓" : "↑"}</span>}
                      </span>
                    </HoverTip>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data?.rows.map((r) => {
                const k = rowKey(r);
                return (
                  <tr key={k} className={k === selectedKey ? "sel" : ""} onClick={() => onSelect(r)}>
                    {cols.map((c) => <Cell key={c} col={c} v={r[c]} />)}
                  </tr>
                );
              })}
              {data && !data.rows.length && (
                <tr><td colSpan={Math.max(cols.length, 1)} className="txt muted" style={{ padding: 24 }}>Sin trades con estos filtros.</td></tr>
              )}
            </tbody>
          </table>
          {!data && !error && <div className="skeleton" style={{ height: 300, margin: 18 }} />}
        </div>
        <div className="pager">
          <span>Página {page + 1} de {pages}</span>
          <button className="btn" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Anterior</button>
          <button className="btn" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>Siguiente</button>
        </div>
      </div>
    </div>
  );
}

function Cell({ col, v }: { col: string; v: unknown }) {
  if (col === "status") {
    const taken = v === "taken";
    return (
      <td className="txt">
        <span className="pill"><span className="dot" style={{ background: taken ? "var(--good)" : "var(--text-muted)" }} />{taken ? "ejecutado" : "saltado"}</span>
      </td>
    );
  }
  if (col === "exit_reason" && typeof v === "string") {
    const color = v === "stop_loss" ? "var(--critical)" : v === "take_profit" ? "var(--good)" : "var(--text-muted)";
    return <td className="txt"><span className="pill"><span className="dot" style={{ background: color }} />{v}</span></td>;
  }
  const t = tone(col, v);
  return <td className={`${TEXT_COLS.has(col) ? "txt" : ""} ${t > 0 ? "pos" : t < 0 ? "neg" : ""}`}>{fmtAuto(col, v)}</td>;
}
