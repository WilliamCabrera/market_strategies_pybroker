"""vertical_spike_hod_ibs_py_broker: vertical_spike_hod_py_broker con filtro de IBS en la señal.

Estrategia propia con su [[run]] en el config (strategy = "vertical_spike_hod_ibs", solo pybroker).
Reglas (sin lookahead, 1 acción):
  - Señal: una vela del día, premarket incluido (desde 04:00), que cierra por encima de
    previous_day_close * (1 + gap/100) Y cuyo IBS = (close - low) / (high - low) < ibs del
    config (0.2, 0.3, ...). Vela sin rango (high == low): no hay señal.
  - Entrada: short al OPEN de la vela siguiente, si esa vela termina a más tardar a las 15:50.
  - Stop loss: el MÁS CERCANO a la entrada de entry * (1 + risk/100) y HOD * 1.05 (HOD hasta la
    vela de la señal, o la entrada si es mayor), como vertical_spike_hod_py_broker.
  - Take profit: entry * (1 - target/100).
  - Cierre forzado: a más tardar a las 15:50. Un trade abierto a la vez; re-entrada tras la salida.
"""

from __future__ import annotations

from dataclasses import replace

from strategies.small_caps.py_broker.vertical_spike_hod_py_broker import SPEC as VERTICAL_SPIKE_HOD

SPEC = replace(VERTICAL_SPIKE_HOD, name="vertical_spike_hod_ibs_py_broker", base="vertical_spike_hod_ibs",
               file_tag="hod_ibs")
