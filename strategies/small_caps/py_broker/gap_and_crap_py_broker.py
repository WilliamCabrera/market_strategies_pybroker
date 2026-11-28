"""gap_and_crap_py_broker: variante con pybroker de strategies/small_caps/gap_and_crap.py.

Reglas (las mismas, sin lookahead, 1 acción):
  - Señal: cierre de la última vela premarket (la anterior a la de 09:30) por encima de
    previous_day_close * (1 + gap_percentage/100).
  - Entrada: short al OPEN de la vela de 09:30. Si no hay vela de 09:30, no hay trade.
  - Stop loss: entry * (1 + risk_prct/100); take profit: entry * (1 - target_prct/100)
    (None = salida EOD). Ver stop_mode en engine_py_broker.
  - EOD: tras el cierre de la última vela antes de las 16:00, salida al open de la siguiente.
  - Un trade como máximo por día (la señal solo existe en la vela anterior a las 09:30).
"""

from __future__ import annotations

import polars as pl

from strategies.small_caps.engine import RTH_END, RTH_START, find_gappers
from strategies.small_caps.py_broker.engine_py_broker import PyBrokerSpec


def entry_ok() -> pl.Expr:
    """La vela siguiente es la de 09:30 (esta es la última vela premarket)."""
    return pl.col("next_start").dt.time() == RTH_START


SPEC = PyBrokerSpec(
    name="gap_and_crap_py_broker",
    base="gap_and_crap",
    side="short",
    close_time=RTH_END,
    prefilter=find_gappers,
    entry_ok=entry_ok,
)
