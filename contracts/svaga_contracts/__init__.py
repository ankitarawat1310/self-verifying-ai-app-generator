"""Shared SVAGA interfaces. Version 1 is frozen at the end of the week 1 MVP.

Changing anything in this package after the freeze needs agreement from all three owners,
because the orchestrator (AK), the platform (KSS) and the repair service (AR) all depend on it.
"""

from .bundle import BundleFile, BundleManifest, GateCheck, compute_build_hash
from .contract import (
    AcceptanceRule,
    AppSpec,
    Contract,
    EntitySpec,
    FieldSpec,
    build_contract,
    compile_ddl,
    compile_openapi,
    compile_ui,
    link_fields,
)
from .events import AGENTS, STAGES, Event, EventStatus
from .repair import FailureEvidence, RepairRequest, RepairResponse

SCHEMA_VERSION = "1"

__all__ = [
    "SCHEMA_VERSION",
    "AGENTS",
    "STAGES",
    "AcceptanceRule",
    "AppSpec",
    "BundleFile",
    "BundleManifest",
    "Contract",
    "EntitySpec",
    "Event",
    "EventStatus",
    "FailureEvidence",
    "FieldSpec",
    "GateCheck",
    "RepairRequest",
    "RepairResponse",
    "build_contract",
    "link_fields",
    "compile_ddl",
    "compile_openapi",
    "compile_ui",
    "compute_build_hash",
]
