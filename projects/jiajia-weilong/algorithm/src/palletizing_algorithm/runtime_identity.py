"""Startup identity for service/launcher verification; no planning mutation."""
import hashlib
import os
import sys
from pathlib import Path
from typing import Optional
import uuid


IDENTITY_FILES = ("service.py", "runtime_identity.py", "planner.py", "contracts.py", "models.py",
                  "packing.py", "approach.py", "construction.py", "foundation.py", "repacking.py", "structural.py",
                  "batch_refill.py", "structure_refinement.py", "planning_windows.py", "quality.py", "assemblies.py",
                  "residual_space.py", "platform_completion.py", "layer_blocks.py", "candidate_completion.py")


def implementation_digest(package: Path) -> str:
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import build_identity
        return build_identity()['algorithm_digest']
    digest = hashlib.sha256()
    for name in IDENTITY_FILES:
        digest.update(name.encode("ascii") + b"\0")
        path = package / name
        digest.update(path.read_bytes() if path.is_file() else b"<missing>")
    return digest.hexdigest()


def service_identity(config_path: Optional[Path] = None) -> dict:
    from .planner import PlanningSettings
    package = Path(__file__).resolve().parent
    identity = dict(pid=os.getpid(), instance_id=uuid.uuid4().hex,
                config_path=str(config_path.resolve()) if config_path else None,
                code_source=str(package / "service.py"), implementation_digest=implementation_digest(package),
                capabilities=["strict_construction_height", "construction_top_ge_max_bottom_v2", "complete_quality_v1",
                              "strict_construction_height_required_v1", "gripper_variable_minimum_v1"]
                    if "strict_construction_height" in PlanningSettings.__dataclass_fields__ else [])
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import build_identity
        identity.update(build_id=build_identity()['build_id'], code_source=str(Path(sys.executable).resolve()))
    return identity
