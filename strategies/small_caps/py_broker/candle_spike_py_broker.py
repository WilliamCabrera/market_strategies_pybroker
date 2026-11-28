"""candle_spike_py_broker: short tras un spike excesivo en UNA sola vela (solo pybroker).

Reglas (sin lookahead, 1 acción):
  - Señal: una vela del día, premarket incluido (desde 04:00), con rango
    (high / low - 1) * 100 >= gap del config (500 = la vela va de low a 6x low).
  - Entrada: short al OPEN de la vela siguiente, si esa vela termina a más tardar a las 15:50.
  - Stop loss: entry * (1 + risk_prct/100) (35 %), por toque del high. Sin take profit
    (target omitido en el config = hold hasta EOD).
  - Cierre forzado (EOD): a más tardar a las 15:50 (open de la vela de 15:50).
  - Un solo trade abierto a la vez; tras la salida se puede volver a entrar si otra vela
    da señal.
  - Pre-filtro: rango del día (high máx / low mín, 04:00-16:00) >= gap, y max_close entre
    min_price y max_price de [filters].
"""

from __future__ import annotations

from strategies.small_caps.engine import find_range_spikers
from strategies.small_caps.py_broker.engine_py_broker import PyBrokerSpec
from strategies.small_caps.py_broker.vertical_spike_py_broker import FORCE_CLOSE, entry_ok

SPEC = PyBrokerSpec(
    name="candle_spike_py_broker",
    base="candle_spike",
    side="short",
    close_time=FORCE_CLOSE,
    prefilter=find_range_spikers,
    entry_ok=entry_ok,
    signal="range",
)
