"""Printer selection.

Vertex Apex V2 is the default. PodoPrinter SOLE is an internal profile loaded
from podoprinter_sole.json. Tenant requests cannot select it: the tenant API
key is not an internal key, and an unset internal key fails closed.
"""
from __future__ import annotations

import hmac
import json
import os
from dataclasses import dataclass
from pathlib import Path

APEX_V2_ID = "vertex-apex-v2"
PODOPRINTER_SOLE_ID = "podoprinter-sole"
# Stashed on a queued job's override dict and removed before the slicer sees it.
PRINTER_OVERRIDE_KEY = "_vertexslice_printer_id"
_PLACEHOLDER_KEY = "dev-change-me"
_PROFILE_PATH = Path(__file__).with_name("podoprinter_sole.json")

_APEX_ALIASES = {
    "",
    "vertex-apex-v2",
    "vertex apex v2",
    "apex",
    "apex-v2",
    "apex_v2",
}
_PODO_ALIASES = {
    "podoprinter-sole",
    "podoprinter sole",
    "podoprinter_sole",
}


class PrinterAccessError(PermissionError):
    """A tenant or public caller selected an internal printer."""


class PrinterLimitError(ValueError):
    """A move or a mesh does not fit the selected printer. Geometry is not scaled."""


@dataclass(frozen=True)
class PrinterProfile:
    printer_id: str
    display_name: str
    internal_only: bool
    firmware: str
    firmware_version: str = ""
    board: str = ""
    dsf_version: str = ""
    tool: int = 0
    extrusion: str = ""
    part_fan: int = 0
    x_min: float = 0.0
    x_max: float = 0.0
    x_center: float = 0.0
    y_min: float = 0.0
    y_max: float = 0.0
    z_continuous: bool = False
    x_steps: float = 0.0
    y_steps: float = 0.0
    z_steps: float = 0.0
    e_steps: float = 0.0
    max_extrusion_mm_s: float = 0.0
    max_nozzle_c: float = 0.0
    max_belt_c: float = 0.0
    emit_motion_overrides: bool = False
    emit_pressure_advance: bool = False
    factory_pressure_advance_s: float = 0.0
    position_tolerance_mm: float = 0.05
    belt_angle_deg: float | None = None
    belt_angle_verified: bool = False
    nozzle_diameter_mm: float | None = None
    nozzle_diameter_verified: bool = False
    filament_diameter_mm: float | None = None
    filament_diameter_verified: bool = False
    belt_width_mm: float | None = None
    lights_fan: int = 3
    materials: tuple[str, ...] | None = None
    retract_mm: float = 0.0
    park_y_mm: float = 0.0
    park_clearance_mm: float = 0.0
    park_feed_mm_min: float = 0.0
    belt_margin_mm: float = 0.0
    belt_feed_mm_min: float = 0.0
    belt_prep_mm: float = 0.0
    belt_prep_feed_mm_min: float = 0.0
    belt_settle_mm: float = 0.0
    belt_settle_feed_mm_min: float = 0.0
    must_inspect_macros: tuple[str, ...] = ()
    emit_mixing: bool = False
    infill_line_width_mm: float | None = None
    raw: dict | None = None

    def allows_material(self, material_id: str) -> bool:
        if self.materials is None:
            return True
        return material_id in self.materials

    def check_request(self, material_id: str, nozzle_c: float, belt_c: float) -> None:
        if not self.allows_material(material_id):
            allowed = ", ".join(self.materials or ())
            raise ValueError(
                f"{self.display_name} slices {allowed}. {material_id} is not one of them."
            )
        if self.printer_id == APEX_V2_ID:
            return
        if nozzle_c > self.max_nozzle_c:
            raise PrinterLimitError(
                f"{self.display_name}: nozzle {nozzle_c:g} C exceeds {self.max_nozzle_c:g} C. "
                "Geometry is not scaled."
            )
        if belt_c > self.max_belt_c:
            raise PrinterLimitError(
                f"{self.display_name}: belt {belt_c:g} C exceeds {self.max_belt_c:g} C. "
                "Geometry is not scaled."
            )


# Kendon, 2026-12-03. The loader refuses any other value.
_CONFIRMED = {
    "belt_angle_deg": 45.0,
    "nozzle_diameter_mm": 1.2,
    "filament_diameter_mm": 1.75,
    "belt_width_mm": 150.0,
}


def _confirmed(block: dict, name: str) -> float:
    entry = block[name]
    if not isinstance(entry, dict) or entry.get("verified") is not True:
        raise ValueError(f"confirmed.{name} must be verified")
    value = float(entry["value"])
    expected = _CONFIRMED[name]
    if abs(value - expected) > 1e-9:
        raise ValueError(f"confirmed.{name} must be {expected:g}, got {value:g}")
    return value


def _load_podo(path: Path = _PROFILE_PATH) -> PrinterProfile:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("display_name") != "PodoPrinter SOLE":
        raise ValueError("profile display_name must be PodoPrinter SOLE")
    if data.get("visibility") != "internal":
        raise ValueError("PodoPrinter SOLE visibility must be internal")
    if data.get("firmware") != "reprapfirmware":
        raise ValueError("PodoPrinter SOLE firmware must be reprapfirmware")
    if data.get("extrusion") != "relative":
        raise ValueError("PodoPrinter SOLE extrusion must be relative")
    axes = data["axes"]
    limits = data["limits"]
    if limits.get("emit_motion_overrides") or limits.get("emit_pressure_advance"):
        raise ValueError("PodoPrinter SOLE keeps factory motion limits and factory pressure advance")
    filament = data["filament_system"]
    if filament.get("emit_mixing"):
        raise ValueError("PodoPrinter SOLE must not emit mixing commands")
    infill = data["infill_line_width"]
    if infill.get("applied") or infill.get("baseline_mm") is not None:
        raise ValueError("PodoPrinter infill line width baseline is unset")
    confirmed = data["confirmed"]
    belt_angle = _confirmed(confirmed, "belt_angle_deg")
    nozzle_d = _confirmed(confirmed, "nozzle_diameter_mm")
    filament_d = _confirmed(confirmed, "filament_diameter_mm")
    belt_width = _confirmed(confirmed, "belt_width_mm")
    start = data["start_gcode"]
    end = data["end_gcode"]
    if abs((float(axes["x"]["max"]) - float(axes["x"]["min"])) - belt_width) > 1e-6:
        raise ValueError("belt width must equal the X travel")
    if abs(float(axes["x"]["center"]) - 75.0) > 1e-6:
        raise ValueError("print center is X75")
    if start.get("emit_g28") or start.get("call") != "G32":
        raise ValueError("PodoPrinter SOLE start calls G32 and does not emit G28")
    if int(start.get("lights_fan", 3)) != 3:
        raise ValueError("Fan 3 is the factory light")
    return PrinterProfile(
        printer_id=str(data["id"]),
        display_name=str(data["display_name"]),
        internal_only=True,
        firmware="reprapfirmware",
        firmware_version=str(data["firmware_version"]),
        board=str(data["board"]),
        dsf_version=str(data["dsf_version"]),
        tool=int(data["tool"]),
        extrusion="relative",
        part_fan=int(data["part_fan"]),
        x_min=float(axes["x"]["min"]),
        x_max=float(axes["x"]["max"]),
        x_center=float(axes["x"]["center"]),
        y_min=float(axes["y"]["min"]),
        y_max=float(axes["y"]["max"]),
        z_continuous=bool(axes["z"]["continuous"]),
        x_steps=float(axes["x"]["steps_per_mm"]),
        y_steps=float(axes["y"]["steps_per_mm"]),
        z_steps=float(axes["z"]["steps_per_mm"]),
        e_steps=float(axes["e"]["steps_per_mm"]),
        max_extrusion_mm_s=float(axes["e"]["max_speed_mm_s"]),
        max_nozzle_c=float(limits["max_nozzle_c"]),
        max_belt_c=float(limits["max_belt_c"]),
        emit_motion_overrides=False,
        emit_pressure_advance=False,
        factory_pressure_advance_s=float(limits["factory_pressure_advance_s"]),
        position_tolerance_mm=float(limits["position_tolerance_mm"]),
        belt_angle_deg=belt_angle,
        belt_angle_verified=True,
        nozzle_diameter_mm=nozzle_d,
        nozzle_diameter_verified=True,
        filament_diameter_mm=filament_d,
        filament_diameter_verified=True,
        belt_width_mm=belt_width,
        lights_fan=3,
        materials=tuple(data["materials"]),
        retract_mm=float(end["retract_mm"]),
        park_y_mm=float(end["park_y_mm"]),
        park_clearance_mm=float(end["park_clearance_mm"]),
        park_feed_mm_min=float(end["park_feed_mm_min"]),
        belt_margin_mm=float(end["belt_margin_mm"]),
        belt_feed_mm_min=float(end["belt_feed_mm_min"]),
        belt_prep_mm=0.0,
        belt_prep_feed_mm_min=0.0,
        belt_settle_mm=0.0,
        belt_settle_feed_mm_min=0.0,
        must_inspect_macros=tuple(data["must_inspect_macros"]),
        emit_mixing=False,
        infill_line_width_mm=None,
        raw=data,
    )


APEX_V2 = PrinterProfile(
    printer_id=APEX_V2_ID,
    display_name="Vertex Apex V2",
    internal_only=False,
    firmware="klipper",
    materials=None,
)

PODOPRINTER_SOLE = _load_podo()


def resolve_printer(name: str | None) -> PrinterProfile:
    """Empty and the Apex aliases are Vertex Apex V2. Unknown names raise ValueError."""
    key = "" if name is None else str(name).strip().lower()
    if key in _APEX_ALIASES:
        return APEX_V2
    if key in _PODO_ALIASES:
        return PODOPRINTER_SOLE
    raise ValueError(f"Unknown printer: {name}")


def configured_internal_key() -> str:
    return os.environ.get("VERTEXSLICE_INTERNAL_API_KEY", "")


def internal_access_configured(tenant_key: str) -> bool:
    """True when dogfood has a real key that is not the tenant key."""
    configured = configured_internal_key()
    if not configured or configured == _PLACEHOLDER_KEY:
        return False
    if configured == tenant_key:
        return False
    return True


def _keys_match(presented: str | None, configured: str) -> bool:
    if not presented or not configured or len(presented) != len(configured):
        return False
    return hmac.compare_digest(presented, configured)


def authorize_printer(printer: PrinterProfile, presented_key: str | None, tenant_key: str) -> None:
    """Internal printers require VERTEXSLICE_INTERNAL_API_KEY. The tenant key is not enough."""
    if not printer.internal_only:
        return
    configured = configured_internal_key()
    if not internal_access_configured(tenant_key) or not _keys_match(presented_key, configured):
        raise PrinterAccessError(f"{printer.display_name} is internal dogfood only")


def list_printers(include_internal: bool) -> list[dict]:
    rows = [
        {
            "id": APEX_V2.printer_id,
            "name": APEX_V2.display_name,
            "default": True,
            "visibility": "public",
        }
    ]
    if include_internal:
        rows.append(
            {
                "id": PODOPRINTER_SOLE.printer_id,
                "name": PODOPRINTER_SOLE.display_name,
                "default": False,
                "visibility": "internal",
            }
        )
    return rows
