"""Registro de las estrategias py_broker: nombre -> PyBrokerSpec.

Los parámetros (gap, risk, target, timeframe) se leen del [[run]] de la estrategia base en
config/small_caps_strategies.toml (vertical_spike_py_broker usa los de vertical_spike). Las que
solo existen en pybroker llevan `engine = "py_broker"` en su [[run]]. Varias specs pueden
compartir base.
"""

from strategies.small_caps.py_broker.candle_spike_py_broker import SPEC as CANDLE_SPIKE
from strategies.small_caps.py_broker.gap_and_crap_py_broker import SPEC as GAP_AND_CRAP
from strategies.small_caps.py_broker.vertical_spike_hod_ibs_py_broker import SPEC as VERTICAL_SPIKE_HOD_IBS
from strategies.small_caps.py_broker.vertical_spike_hod_py_broker import SPEC as VERTICAL_SPIKE_HOD
from strategies.small_caps.py_broker.vertical_spike_py_broker import SPEC as VERTICAL_SPIKE

from strategies.results import FILE_TAGS

PY_BROKER_STRATEGIES = {s.name: s for s in (CANDLE_SPIKE, GAP_AND_CRAP, VERTICAL_SPIKE, VERTICAL_SPIKE_HOD,
                                              VERTICAL_SPIKE_HOD_IBS)}

assert all(s.file_tag is None or s.file_tag in FILE_TAGS for s in PY_BROKER_STRATEGIES.values()), \
    "file_tag de una spec py_broker sin registrar en strategies/results.py FILE_TAGS"


def pairs(specs, combos):
    """[(spec, combo)]: cada combinación del config con cada spec elegida de su base."""
    return [(s, c) for c in combos for s in specs if s.base == c.strategy]
