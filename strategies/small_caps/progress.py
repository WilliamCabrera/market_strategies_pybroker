"""Progreso de tareas largas (backtest, estadísticas diarias) en una línea por actualización.

Ejemplo de salida:
    [backtest] ███████░░░░░░░░░░░░░  37% · 690/1860 lotes · días 460/1250 · 5,210 trades · 0:20 · quedan ~0:34

Se imprime una línea nueva (no se sobrescribe) para que se lea bien también en los logs
(logs/strategies.log, cron, Ofelia): cada 5 % de avance o cada 15 s, y al terminar.
"""

from __future__ import annotations

import time


def fmt_duration(seconds: float) -> str:
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class Progress:
    def __init__(self, label: str, total: int, unit: str, every_pct: float = 5, every_s: float = 15,
                 width: int = 20, enabled: bool = True):
        self.label, self.total, self.unit = label, max(total, 1), unit
        self.every_pct, self.every_s, self.width, self.enabled = every_pct, every_s, width, enabled
        self.done = 0
        self.t0 = self.last_t = time.time()
        self.last_pct = -every_pct

    def update(self, n: int = 1, **extra) -> None:
        """Avanza n unidades. `extra`: textos a mostrar, p. ej. dias="460/1250", trades="5,210"."""
        self.done += n
        if not self.enabled:
            return
        now = time.time()
        pct = 100 * self.done / self.total
        finished = self.done >= self.total
        if not (finished or pct - self.last_pct >= self.every_pct or now - self.last_t >= self.every_s):
            return
        self.last_pct, self.last_t = pct, now
        elapsed = now - self.t0
        filled = int(self.width * self.done / self.total)
        bar = "█" * filled + "░" * (self.width - filled)
        parts = [f"{pct:3.0f}%", f"{self.done}/{self.total} {self.unit}"]
        parts += [f"{k} {v}" for k, v in extra.items()]
        parts.append(fmt_duration(elapsed))
        if finished:
            parts.append("terminado")
        elif self.done:
            parts.append(f"quedan ~{fmt_duration(elapsed / self.done * (self.total - self.done))}")
        print(f"[{self.label}] {bar} " + " · ".join(parts), flush=True)
