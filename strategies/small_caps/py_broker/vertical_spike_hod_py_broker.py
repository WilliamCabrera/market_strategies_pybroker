"""vertical_spike_hod_py_broker: vertical_spike_py_broker con stop loss ligado al HOD.

Estrategia propia con su [[run]] en el config (strategy = "vertical_spike_hod", solo pybroker).
Mismas reglas que vertical_spike_py_broker (señal por gap, entrada, target, cierre forzado 15:50,
un trade abierto a la vez, premarket incluido). Solo cambia el stop loss: el MÁS CERCANO a la
entrada de
  - entry * (1 + risk_prct/100)                      (35 % con risk = 35)
  - HOD * (1 + 5/100)                                (HOD + 5 %)
con HOD = máximo high del día (desde 04:00) hasta la vela de la señal incluida, o el precio de
entrada si es mayor; sin lookahead. Solo con stops touch.
"""

from __future__ import annotations

from dataclasses import replace

from strategies.small_caps.py_broker.vertical_spike_py_broker import SPEC as VERTICAL_SPIKE

HOD_STOP_PRCT = 5.0

SPEC = replace(VERTICAL_SPIKE, name="vertical_spike_hod_py_broker", base="vertical_spike_hod",
               hod_stop_prct=HOD_STOP_PRCT, file_tag="hod")
