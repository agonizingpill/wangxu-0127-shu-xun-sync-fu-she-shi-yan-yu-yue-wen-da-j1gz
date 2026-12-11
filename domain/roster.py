"""Roster compatibility entry point for the two-station authorization roster."""
from domain.duty_inspection import *  # noqa: F401,F403
from domain.duty_inspection import (  # noqa: F401
    STATIONS,
    load_roster_groups,
    list_roster,
    roster_spec,
    seed_scenario,
)
