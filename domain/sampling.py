"""Sampling compatibility entry point for the balanced pair sampler."""
from domain.duty_inspection import *  # noqa: F401,F403
from domain.duty_inspection import DutySampler as BalancedSampler  # noqa: F401
from domain.duty_inspection import DutySampler as Sampler  # noqa: F401
from domain.duty_inspection import (  # noqa: F401
    balanced_pair,
    choose_two,
    coverage_report,
    route_for_pair,
    roster_spec,
)
