"""Next-generation palletizing workstation.

The package intentionally depends on the existing domain and planning modules
through adapters.  It lets the UI, scheduler and host protocol evolve without
rewriting the validated geometry core in the same step.
"""

from .planning import PlanningConfig, PlanningEngine

__all__ = ["PlanningConfig", "PlanningEngine"]
