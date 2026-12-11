"""Plural compatibility entry point for inspection-order callers."""
from domain.duty_inspection import *  # noqa: F401,F403
from domain.duty_inspection import (  # noqa: F401
    DutySampler,
    benchmark_open,
    coverage_report,
    inspect_order,
    list_orders,
    open_shift,
    retry_shift,
    seed_scenario,
)
