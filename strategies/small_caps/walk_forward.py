"""Plan de backtest por fechas: desarrollo (walk-forward IS/OOS) + holdout final.

Los datos no se separan ni se copian: config/walk_forward.toml solo guarda fechas.

  DESARROLLO (3 primeros años)   aquí se prueba y se optimiza, con ventanas walk-forward:
                                 12 meses IS + 6 meses OOS, deslizando 6 meses
      W01  IS 2021-12-01 → 2022-11-30   OOS 2022-12-01 → 2023-05-31
      W02  IS 2022-06-01 → 2023-05-31   OOS 2023-06-01 → 2023-11-30
      W03  IS 2022-12-01 → 2023-11-30   OOS 2023-12-01 → 2024-05-31
      W04  IS 2023-06-01 → 2024-05-31   OOS 2024-06-01 → 2024-11-30
  HOLDOUT (todo lo posterior)    fuera de muestra final: solo para comprobar si la estrategia
      2024-12-01 → último día    ya optimizada se mantiene. No se usa para optimizar.

Generar (o regenerar) el fichero:
    python -m strategies.small_caps.walk_forward --start 2021-12-01 --dev-years 3 \
        [--is-months 12 --oos-months 6 --step-months 6]
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from datetime import date as Date, timedelta
from pathlib import Path

from strategies.small_caps.engine import PROJECT_ROOT

DEFAULT_PLAN = PROJECT_ROOT / "config" / "walk_forward.toml"
# all = backtest completo (IS + OOS de las ventanas + holdout); both = solo desarrollo (IS + OOS)
PHASES = ("all", "both", "is", "oos", "holdout")


@dataclass(frozen=True)
class Period:
    window: str      # W01, W02, ... o HOLDOUT
    phase: str       # "is" | "oos" | "holdout"
    start: Date
    end: Date

    @property
    def name(self) -> str:
        if self.phase == "holdout":
            return "HOLDOUT"  # nombre fijo: el holdout crece cada día (make holdout-update)
        return f"{self.window}_{self.phase.upper()}_{self.start}_{self.end}"


def add_months(d: Date, months: int) -> Date:
    m = d.month - 1 + months
    return Date(d.year + m // 12, m % 12 + 1, 1)


def generate(start: Date, dev_years: int, is_months: int, oos_months: int, step_months: int) -> dict:
    """Desarrollo = [start, start + dev_years); ventanas con el OOS completo dentro de él.
    Holdout = desde el fin del desarrollo, sin fecha de fin (hasta el último día descargado)."""
    if start.day != 1:
        sys.exit("--start debe ser el día 1 de un mes")
    dev_end = add_months(start, 12 * dev_years) - timedelta(days=1)
    windows, k = [], 0
    while True:
        is_start = add_months(start, k * step_months)
        oos_start = add_months(is_start, is_months)
        oos_end = add_months(oos_start, oos_months) - timedelta(days=1)
        if oos_end > dev_end:
            break
        windows.append({"id": f"W{k + 1:02d}", "is_start": is_start, "is_end": oos_start - timedelta(days=1),
                        "oos_start": oos_start, "oos_end": oos_end})
        k += 1
    return {"development": {"start": start, "end": dev_end},
            "holdout": {"start": dev_end + timedelta(days=1)},
            "window": windows}


def write_plan(plan: dict, path: Path, header: str) -> None:
    dev, hold = plan["development"], plan["holdout"]
    lines = [header, "",
             "# Zona de desarrollo: pruebas y optimización (ventanas walk-forward de abajo)",
             "[development]", f"start = {dev['start']}", f"end   = {dev['end']}", "",
             "# Fuera de muestra final: no se usa para optimizar. Sin `end` = hasta el último día descargado",
             "[holdout]", f"start = {hold['start']}"]
    if hold.get("end"):
        lines.append(f"end   = {hold['end']}")
    lines.append("")
    for w in plan["window"]:
        lines += ["[[window]]", f'id = "{w["id"]}"',
                  f"is_start  = {w['is_start']}", f"is_end    = {w['is_end']}",
                  f"oos_start = {w['oos_start']}", f"oos_end   = {w['oos_end']}", ""]
    path.write_text("\n".join(lines))


def load_plan(path: Path = DEFAULT_PLAN) -> dict:
    if not path.exists():
        sys.exit(f"No existe {path}. Genéralo con: make walk-forward-windows START=YYYY-MM-01")
    with open(path, "rb") as f:
        plan = tomllib.load(f)
    dev, hold, windows = plan.get("development"), plan.get("holdout"), plan.get("window", [])
    if not dev or not {"start", "end"} <= set(dev):
        sys.exit(f"{path}: falta [development] con start y end")
    if not hold or "start" not in hold:
        sys.exit(f"{path}: falta [holdout] con start")
    if hold["start"] <= dev["end"]:
        sys.exit(f"{path}: el holdout debe empezar después del fin del desarrollo ({dev['end']})")
    if hold.get("end") and hold["end"] < hold["start"]:
        sys.exit(f"{path}: [holdout] end < start")
    if not windows:
        sys.exit(f"{path}: no hay ninguna [[window]]")
    seen = set()
    for w in windows:
        missing = {"id", "is_start", "is_end", "oos_start", "oos_end"} - set(w)
        if missing:
            sys.exit(f"{path}: ventana {w.get('id')}: faltan {sorted(missing)}")
        if w["id"] in seen or w["id"] == "HOLDOUT":
            sys.exit(f"{path}: id de ventana repetido o reservado: {w['id']}")
        seen.add(w["id"])
        if not (w["is_start"] <= w["is_end"] < w["oos_start"] <= w["oos_end"]):
            sys.exit(f"{path}: {w['id']}: las fechas deben cumplir is_start <= is_end < oos_start <= oos_end")
        if w["is_start"] < dev["start"] or w["oos_end"] > dev["end"]:
            sys.exit(f"{path}: {w['id']}: la ventana se sale de la zona de desarrollo "
                     f"({dev['start']} → {dev['end']})")
    return plan


def periods(plan: dict, phase: str, last_day: Date, ids: list[str] | None = None) -> list[Period]:
    """Periodos a correr.
    phase: "all" (IS + OOS + holdout) | "both" (IS + OOS de las ventanas de desarrollo) |
           "is" | "oos" | "holdout".
    ids: subconjunto de ventanas (no aplica al holdout). last_day: último día descargado."""
    if phase == "all":
        return periods(plan, "both", last_day, ids) + periods(plan, "holdout", last_day)
    if phase == "holdout":
        if ids:
            sys.exit("--windows no aplica al holdout")
        h = plan["holdout"]
        return [Period("HOLDOUT", "holdout", h["start"], min(h.get("end") or last_day, last_day))]
    windows = plan["window"]
    if ids:
        unknown = set(ids) - {w["id"] for w in windows}
        if unknown:
            sys.exit(f"Ventanas desconocidas: {', '.join(sorted(unknown))}")
        windows = [w for w in windows if w["id"] in ids]
    phases = ("is", "oos") if phase == "both" else (phase,)
    return [Period(w["id"], ph, w[f"{ph}_start"], w[f"{ph}_end"]) for w in windows for ph in phases]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=Date.fromisoformat, required=True, help="inicio del desarrollo (día 1 de un mes)")
    ap.add_argument("--dev-years", type=int, default=3, help="años de la zona de desarrollo")
    ap.add_argument("--is-months", type=int, default=12)
    ap.add_argument("--oos-months", type=int, default=6)
    ap.add_argument("--step-months", type=int, default=6)
    ap.add_argument("--out", type=Path, default=DEFAULT_PLAN)
    args = ap.parse_args()

    plan = generate(args.start, args.dev_years, args.is_months, args.oos_months, args.step_months)
    header = (f"# Plan de backtest: {args.dev_years} años de desarrollo con ventanas walk-forward "
              f"({args.is_months} meses IS + {args.oos_months} meses OOS, deslizando {args.step_months} meses)\n"
              f"# y holdout final con todo lo posterior.\n"
              f"# Generado con: python -m strategies.small_caps.walk_forward --start {args.start} "
              f"--dev-years {args.dev_years} --is-months {args.is_months} --oos-months {args.oos_months} "
              f"--step-months {args.step_months}\n"
              f"# Se puede editar a mano; los datos no se tocan.")
    write_plan(plan, args.out, header)
    d, h = plan["development"], plan["holdout"]
    print(f"Plan escrito en {args.out}")
    print(f"  Desarrollo {d['start']} → {d['end']}")
    for w in plan["window"]:
        print(f"    {w['id']}  IS {w['is_start']} → {w['is_end']}   OOS {w['oos_start']} → {w['oos_end']}")
    print(f"  Holdout    {h['start']} → último día descargado")


if __name__ == "__main__":
    main()
