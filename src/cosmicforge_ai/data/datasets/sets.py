"""Every scenario set the dataset builder can use, by name.

A product plugs its training scenarios in here, the same way its tools are listed
in ``products/catalog.py``.
"""

from cosmicforge_ai.data.datasets.general import GENERAL
from cosmicforge_ai.data.datasets.scenarios import ScenarioSet
from cosmicforge_ai.products.karryam.scenarios import KARRYAM

SCENARIO_SETS: dict[str, ScenarioSet] = {s.name: s for s in (GENERAL, KARRYAM)}
