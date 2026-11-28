"""vertical_spike_py_broker: variante con pybroker de strategies/small_caps/vertical_spike.py.

Reglas (las mismas, sin lookahead, 1 acción):
  - Señal: una vela del día, premarket incluido (desde la primera vela, 04:00), cierra por
    encima de previous_day_close * (1 + gap_percentage/100).
  - Entrada: short al OPEN de la vela siguiente, si esa vela termina a más tardar a las 15:50.
  - Stop loss: entry * (1 + risk_prct/100); take profit: entry * (1 - target_prct/100)
    (None = sin target). Ver stop_mode en engine_py_broker.
  - Cierre forzado: a más tardar a las 15:50 (open de la vela de 15:50).
  - Un solo trade abierto a la vez; tras la salida se puede volver a entrar si una vela
    posterior (desde la vela de salida) vuelve a dar señal.
"""

from __future__ import annotations

from datetime import time

import polars as pl

from strategies.small_caps.engine import find_spikers
from strategies.small_caps.py_broker.engine_py_broker import PyBrokerSpec

FORCE_CLOSE = time(15, 50)


def entry_ok() -> pl.Expr:
    """Cualquier vela del día (premarket incluido) cuya vela siguiente termina a más tardar
    a las 15:50."""
    next_start = pl.col("next_start").dt.time()
    next_end = pl.col("next_end").dt.time()
    return (next_start < next_end) & (next_end <= FORCE_CLOSE)


SPEC = PyBrokerSpec(
    name="vertical_spike_py_broker",
    base="vertical_spike",
    side="short",
    close_time=FORCE_CLOSE,
    prefilter=find_spikers,
    entry_ok=entry_ok,
)
