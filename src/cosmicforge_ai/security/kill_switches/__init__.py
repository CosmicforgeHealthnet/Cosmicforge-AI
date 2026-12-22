"""(C29) Kill switches: emergency deactivation, effective within 60 seconds (spec 17.7).

Scopes: the whole ``platform``, all ``writes`` (read-only mode), one ``product``
integration, one model ``provider``, one ``model``, one ``tool``, one ``agent``.

- ``board``: the per-process switchboard. Checks refuse when a switch is on, and fail
  closed when the switches can't be read.
- ``store``: turning switches on and off, audited in the same transaction.
- ``signals``: Valkey messages so every process sees a change at once.
- ``products``: a product's registry status (lifecycle pause), checked with the switches.

Turned on by staff through ``/v1/admin`` (``administration``), or from the server
when everything else is down:

    uv run python -m cosmicforge_ai.security.kill_switches --help
"""

from cosmicforge_ai.security.kill_switches.board import (
    Scope,
    Switch,
    Switchboard,
    board,
    install,
)
from cosmicforge_ai.security.kill_switches.products import ProductSwitch, not_connected

__all__ = ["ProductSwitch", "Scope", "Switch", "Switchboard", "board", "install", "not_connected"]
