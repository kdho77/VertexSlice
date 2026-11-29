# Native slicer project handoff

Start with [IMPLEMENTATION_SPEC.md](IMPLEMENTATION_SPEC.md) and [REFERENCES.md](REFERENCES.md).

All five reference artifacts are now included in this branch as a checksum-verified split archive. From the repo root:

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
```

Use those extracted files for Phase 0. No separate transfer from the Founder is necessary. The public archive removes identifying G-code comments but preserves executable commands; the anatomical STL and experimental insole G-code are exact.

The PM should assign Phase 0 to Grok 4.7 (fast=false) and stop at its report. Do not modify safety gates, deploy, merge, alter production or send printer commands. Orca remains the default. See the specification for the rest of the engineering requirements.
