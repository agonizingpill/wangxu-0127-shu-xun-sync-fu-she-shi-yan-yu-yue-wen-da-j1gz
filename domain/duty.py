"""Compatibility entry point for the duty inspection scenario.

The implementation lives in :mod:`domain.duty_inspection`; this module keeps
the shorter ``domain.duty`` import name used by the command table and tests.
"""
from domain.duty_inspection import *  # noqa: F401,F403
from domain.duty_inspection import (  # noqa: F401
    DEFAULT_SEED,
    AUTHORIZATION_VERSIONS,
    COVERAGE_SHIFTS,
    DutySampler,
    GROUP_COUNT,
    GROUPS_PER_STATION,
    PERF_THRESHOLD_MS,
    STATIONS,
    benchmark_open,
    balanced_pair,
    coverage_report,
    evaluate_item,
    inspect_order,
    list_orders,
    list_roster,
    load_roster_groups,
    open_shift,
    retry_shift,
    route_for_pair,
    roster_spec,
    seed_scenario,
)
