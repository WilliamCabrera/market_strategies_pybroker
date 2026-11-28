import { useEffect, useState } from "react";
import type { Catalog, Params } from "../api";
import { InfoTip } from "./InfoTip";

const BENCHMARKS = ["IWM", "SPY", "QQQ"];

interface Props {
  catalog: Catalog;
  value: Params;
  onChange: (p: Params) => void;
}

const label = (s: string) => s.replace(/_py_broker$/, "").replace(/_/g, " ");

/** Campo numérico que no emite mientras se escribe un valor inválido o vacío. */
function NumField({ value, onChange, step, min, ...rest }: { value: number; onChange: (v: number) => void; step?: number; min?: number; "aria-label"?: string }) {
  const [txt, setTxt] = useState(String(value));
  useEffect(() => setTxt(String(value)), [value]);
  return (
    <input
      className="input num"
      inputMode="decimal"
      type="number"
      step={step}
      min={min}
      value={txt}
      onChange={(e) => {
        setTxt(e.target.value);
        const v = parseFloat(e.target.value);
        if (Number.isFinite(v) && (min === undefined || v >= min)) onChange(v);
      }}
      {...rest}
    />
  );
}

/** Rango mín–máx opcional; vacío = sin límite. Solo emite valores numéricos válidos. */
function RangeField({ label, min, max, step, onChange }: { label: string; min: string; max: string; step: number; onChange: (lo: string, hi: string) => void }) {
  const [lo, setLo] = useState(min);
  const [hi, setHi] = useState(max);
  useEffect(() => setLo(min), [min]);
  useEffect(() => setHi(max), [max]);
  const ok = (v: string) => v.trim() === "" || Number.isFinite(parseFloat(v));
  const emit = (l: string, h: string) => ok(l) && ok(h) && onChange(l.trim(), h.trim());
  const invalid = lo !== "" && hi !== "" && parseFloat(lo) > parseFloat(hi);
  return (
    <div className="field">
      <span>{label}</span>
      <div className="row2">
        <input className={`input num ${invalid ? "invalid" : ""}`} type="number" inputMode="decimal" step={step} placeholder="mín" value={lo} aria-label={`${label} mínimo`}
          onChange={(e) => { setLo(e.target.value); emit(e.target.value, hi); }} />
        <input className={`input num ${invalid ? "invalid" : ""}`} type="number" inputMode="decimal" step={step} placeholder="máx" value={hi} aria-label={`${label} máximo`}
          onChange={(e) => { setHi(e.target.value); emit(lo, e.target.value); }} />
      </div>
      {invalid && <small className="field-error">El mínimo es mayor que el máximo: no queda ningún trade.</small>}
    </div>
  );
}

export function ParamsPanel({ catalog, value: p, onChange }: Props) {
  const set = (patch: Partial<Params>) => onChange({ ...p, ...patch });
  const combos = catalog.combinations;
  const families = [...new Set(combos.map((c) => c.family))];
  const strategiesOf = (f: string) => [...new Set(combos.filter((c) => c.family === f).map((c) => c.strategy))];
  const forStrategy = combos.filter((c) => c.strategy === p.strategy);
  const paramTags = [...new Set(forStrategy.map((c) => c.params))];
  const forParams = forStrategy.filter((c) => c.params === p.params);
  const timeframes = [...new Set(forParams.map((c) => c.timeframe))];
  const stopsList = [...new Set(forParams.filter((c) => c.timeframe === p.timeframe).map((c) => c.stops))];
  const combo = forParams.find((c) => c.timeframe === p.timeframe && c.stops === p.stops);
  const periods = combo?.periods ?? [];
  const customBench = p.benchmark && !BENCHMARKS.includes(p.benchmark);

  // al cambiar estrategia/params, corrige las opciones que dejan de existir
  const pick = (patch: Partial<Params>) => {
    const n = { ...p, ...patch };
    const fs = combos.filter((c) => c.strategy === n.strategy);
    if (!fs.some((c) => c.params === n.params)) n.params = fs[0]?.params ?? "";
    const fp = fs.filter((c) => c.params === n.params);
    if (!fp.some((c) => c.timeframe === n.timeframe)) n.timeframe = fp[0]?.timeframe ?? "";
    const ft = fp.filter((c) => c.timeframe === n.timeframe);
    if (!ft.some((c) => c.stops === n.stops)) n.stops = ft[0]?.stops ?? "touch";
    const per = ft.find((c) => c.stops === n.stops)?.periods ?? [];
    if (!per.includes(n.period)) n.period = per.includes("FULL") ? "FULL" : per[0] ?? "";
    onChange(n);
  };

  return (
    <>
      <div className="group">
        <div className="group-title">Estrategia</div>
        <label className="field">
          <span>Estrategia</span>
          <select className="select" value={p.strategy} onChange={(e) => pick({ strategy: e.target.value })}>
            {families.map((f) => (
              <optgroup key={f} label={f.replace(/_/g, " ")}>
                {strategiesOf(f).map((s) => <option key={s} value={s}>{label(s)}</option>)}
              </optgroup>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Parámetros <InfoTip text="Combinaciones con backtest. Small caps: gap (umbral de gap %), risk (stop %) y tp (take profit %; eod = sin target). ORB: activo y duración del rango (TQQQ_range15min). Para otros valores hay que correr el backtest." /></span>
          <select className="select" value={p.params} onChange={(e) => pick({ params: e.target.value })}>
            {paramTags.map((t) => <option key={t} value={t}>{t}</option>)}
          </select>
        </label>
        <div className="row2">
          <label className="field">
            <span>Timeframe</span>
            <select className="select" value={p.timeframe} onChange={(e) => pick({ timeframe: e.target.value })}>
              {timeframes.map((t) => <option key={t}>{t}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Stops <InfoTip text="touch: stop/target saltan al tocar high/low y salen al open siguiente. intrabar: stops nativos de pybroker al precio del stop." /></span>
            <select className="select" value={p.stops} onChange={(e) => pick({ stops: e.target.value })}>
              {stopsList.map((t) => <option key={t}>{t}</option>)}
            </select>
          </label>
        </div>
        <label className="field">
          <span>Periodo <InfoTip text="Ventanas walk-forward (IS = in sample, OOS = out of sample), HOLDOUT (validación final) o FULL (todo el historial)." /></span>
          <select className="select" value={p.period} onChange={(e) => set({ period: e.target.value })}>
            {periods.map((t) => <option key={t} value={t}>{t.replace(/_/g, " ")}</option>)}
          </select>
        </label>
        <div className="row2">
          <label className="field"><span>Desde</span><input className="input" type="date" value={p.date_from} onChange={(e) => set({ date_from: e.target.value })} /></label>
          <label className="field"><span>Hasta</span><input className="input" type="date" value={p.date_to} onChange={(e) => set({ date_to: e.target.value })} /></label>
        </div>
      </div>

      <div className="group">
        <div className="group-title">Filtros <InfoTip text="Solo se simulan los trades dentro de estos rangos (stats, curva y tabla). Precio = precio de entrada; gap = entrada vs cierre del día anterior (gap_from_prev_day). Ambos se conocen al entrar, sin lookahead. Vacío = sin límite." /></div>
        <RangeField label="Precio de entrada ($)" min={p.price_min} max={p.price_max} step={0.5} onChange={(lo, hi) => set({ price_min: lo, price_max: hi })} />
        <RangeField label="Gap de entrada (%)" min={p.gap_min} max={p.gap_max} step={5} onChange={(lo, hi) => set({ gap_min: lo, gap_max: hi })} />
        {(p.price_min || p.price_max || p.gap_min || p.gap_max) && (
          <button className="btn ghost" onClick={() => set({ price_min: "", price_max: "", gap_min: "", gap_max: "" })}>Quitar filtros</button>
        )}
      </div>

      <div className="group">
        <div className="group-title">Cuenta</div>
        <label className="field">
          <span>Capital inicial ($)</span>
          <NumField value={p.initial_equity} min={1} step={1000} onChange={(v) => set({ initial_equity: v })} aria-label="Capital inicial" />
        </label>
        <div className="field">
          <span>Riesgo por trade <InfoTip text="acciones = riesgo $ / |stop − entrada|. Si salta el stop se pierde aprox. el riesgo." /></span>
          <div className="row2">
            <div className="segmented" role="group" aria-label="Unidad de riesgo">
              <button className={p.risk_mode === "pct" ? "on" : ""} onClick={() => set({ risk_mode: "pct", risk_value: p.risk_mode === "pct" ? p.risk_value : 1 })}>%</button>
              <button className={p.risk_mode === "usd" ? "on" : ""} onClick={() => set({ risk_mode: "usd", risk_value: p.risk_mode === "usd" ? p.risk_value : 250 })}>$</button>
            </div>
            <NumField value={p.risk_value} min={0.0001} step={p.risk_mode === "pct" ? 0.25 : 50} onChange={(v) => set({ risk_value: v })} aria-label="Riesgo por trade" />
          </div>
        </div>
        <div className="field">
          <span>Sizing <InfoTip text="compound: el % de riesgo se aplica al equity actual (interés compuesto). fixed: al capital inicial." /></span>
          <div className="segmented" role="group" aria-label="Sizing">
            {catalog.sizings.map((s) => (
              <button key={s} className={p.sizing === s ? "on" : ""} onClick={() => set({ sizing: s })}>{s}</button>
            ))}
          </div>
        </div>
      </div>

      <div className="group">
        <div className="group-title">Comisiones <InfoTip text="Estándar IBKR Pro fixed: 0.005 $/acción, mínimo 1 $, máximo 1 % del valor de la orden; en entrada y salida." /></div>
        <div className="row3">
          <label className="field"><span>$/acción</span><NumField value={p.commission_per_share} min={0} step={0.001} onChange={(v) => set({ commission_per_share: v })} aria-label="Comisión por acción" /></label>
          <label className="field"><span>Mín $</span><NumField value={p.commission_min} min={0} step={0.5} onChange={(v) => set({ commission_min: v })} aria-label="Comisión mínima" /></label>
          <label className="field"><span>Máx %</span><NumField value={p.commission_max_pct} min={0} step={0.1} onChange={(v) => set({ commission_max_pct: v })} aria-label="Comisión máxima" /></label>
        </div>
      </div>

      <div className="group">
        <div className="group-title">Buy & hold</div>
        <div className="chips" role="group" aria-label="Benchmark">
          {BENCHMARKS.map((b) => (
            <button key={b} className={`chip ${p.benchmark === b ? "on" : ""}`} onClick={() => set({ benchmark: b })}>{b}</button>
          ))}
          <button className={`chip ${!p.benchmark ? "on" : ""}`} onClick={() => set({ benchmark: "" })}>Ninguno</button>
        </div>
        <label className="field">
          <span>Otro símbolo</span>
          <input
            className="input"
            placeholder="p. ej. ARKK"
            defaultValue={customBench ? p.benchmark : ""}
            onKeyDown={(e) => e.key === "Enter" && set({ benchmark: (e.target as HTMLInputElement).value.trim().toUpperCase() })}
            onBlur={(e) => e.target.value.trim() && set({ benchmark: e.target.value.trim().toUpperCase() })}
          />
        </label>
      </div>
    </>
  );
}
