"""Run one prepared slice in a child process (escapes the GIL for native ApexCore)."""

from __future__ import annotations

from server.jobs import PreparedSlice


def prepared_to_blob(prepared: PreparedSlice) -> dict:
    return {
        "model_bytes": prepared.model_bytes,
        "suffix": prepared.suffix,
        "filename": prepared.filename,
        "profile_id": prepared.profile_id,
        "material_id": prepared.material_id,
        "overrides": dict(prepared.overrides),
        "belt_insole_place": prepared.belt_insole_place,
        "timeout_s": prepared.timeout_s,
    }


def run_prepared_blob(blob: dict) -> tuple[str, dict[str, str]]:
    from server.app import run_prepared_slice
    from server.profile_registry import get_profile

    profile = get_profile(blob["profile_id"], material=blob["material_id"])
    if profile is None:
        raise RuntimeError(f"Unknown profile_id: {blob['profile_id']}")
    prepared = PreparedSlice(
        model_bytes=blob["model_bytes"],
        suffix=blob["suffix"],
        filename=blob["filename"],
        profile_id=blob["profile_id"],
        material_id=blob["material_id"],
        profile=profile,
        overrides=dict(blob["overrides"]),
        belt_insole_place=blob["belt_insole_place"],
        timeout_s=blob["timeout_s"],
    )
    return run_prepared_slice(prepared)