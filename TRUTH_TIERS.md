# Truth Tiers — Verification Hierarchy for r1mx

**This is the project's source-of-truth convention.** Every factual claim in this repo —
a memory-map address, a register behaviour, a boot waypoint, an upgrade step — carries a
**verification tier**. The tier says *how much an agent (or human) may trust the claim and
what they must do before acting on it.*

The arbiter is the **QEMU emulator** (`qemu-r1mx`, machine `r1mx-virtex4`) and, where it can
be reached safely, the **live PPC405 over JTAG**. A claim is only as strong as the
reproducible evidence behind it. Prose that merely *asserts* something is **T2 at best** —
it does not become T0 by being written confidently.

> Why this exists: this project has repeatedly been burned by confident-but-wrong docs.
> The base-0/`0x10000` offset error (function names were file offsets, data constants were
> runtime addresses) cost a live hardware session because disproven addresses looked exactly
> like verified ones. Tiers make authority structural instead of tonal.

---

## The tiers

| Tier | Name | Meaning | An agent may… |
|------|------|---------|----------------|
| **T0** | **Verified** | Byte-exact rebuild **or** QEMU↔HW lockstep agree **or** directly observed on silicon. There is a **reproducible command** that re-establishes it. | Act on it without re-verifying. |
| **T1** | **Single-source** | Reproduced in **QEMU only** *or* on **HW only** — not both. Observed captures live here. | Rely on it, but treat it as environment-specific; note which environment. |
| **T2** | **Hypothesis** | Plausible, reasoned, but **not yet tested** against the arbiter. Most `plans/` content. | Use as a lead; **must verify before acting** on hardware. |
| **T3** | **Superseded / Disproven** | Kept for the record, explicitly fenced off. | **Never cite as current.** Reference only to explain *why* it was wrong. |
| **CANON** | **Canonical index** | A master reference doc whose *structure* is authoritative, but whose individual claims each carry their own inline tier. | Trust the organisation; check each claim's inline tier. |

### Promotion rule (how something becomes T0)

A claim graduates to **T0 only when a reproducible command is attached to it** and passes:

- **Byte-exact firmware:** `make -C firmware/reverse/build_32/src verify`
- **Per-unit byte match:** `firmware/scripts/funcmatch.py <unit>`
- **QEMU↔HW agreement:** `firmware/scripts/lockstep_diff.py --bp <addr> …`
- **Observed on silicon:** a JTAG capture under `camera_reports/` with the probe command recorded

The regression set that re-runs every T0 check is **`make verify-all`** (repo root). That suite
*is* the source of truth; the docs narrate it. If a "verified" claim has no entry there, it is
really T1/T2 — fix the tier or add the check.

---

## How to mark a claim

**Per file** — put a machine-readable marker as the first line (an HTML comment, invisible
when rendered):

```
<!-- TIER: T1 — see /TRUTH_TIERS.md -->
```

Valid values: `T0` `T1` `T2` `T3` `CANON`. The notes indexer
(`firmware/scripts/index_notes.py`) reads this marker, stores it as search metadata, and
**excludes T3 by default** so disproven facts don't resurface as answers.

**Per claim** (inside a CANON or mixed doc) — tag inline where authority varies:

```
Load base is `0x10000`. `[T0: make verify]`
The allocator seed is likely a system partition. `[T2: untested]`
The four upgrade waypoints at 0x…/0x… were base-0 file offsets. `[T3: see git log 2026-xx]`
```

---

## Precedence of documents

When two docs disagree, trust in this order:

1. **A passing `make verify-all` check** (executable truth) beats any prose.
2. **`firmware/reverse/build_32/re_reference.md`** (CANON) — the firmware RE master index.
3. **`plans/qemu_xilinx_drivers.md`** — the emulator master index.
4. **`docs/`** — the repair / public-facing knowledge base.
5. Point-in-time investigation logs (`session_blocker_investigation.md`,
   `boot_reconstruction_status.md`, …) — history, not current reference.
6. **`MEMORY.md` + memory files** — cross-session operational lessons (not domain reference).

`CLAUDE.md` / `AGENTS.md` are **routers**, not fact stores: they point to the above and define
this convention. Keep durable facts out of them so they don't drift.

---

## Current classification (proposed — confirm per claim)

Tiers below were assigned by survey of content + memory; **treat as a starting point and
correct as evidence lands.** Per-file markers reflect these.

| Document | Tier | Note |
|----------|------|------|
| `re_reference.md` | CANON | Master RE index; claims need inline tiers over time |
| `RECONSTRUCTION.md`, `PROVENANCE.md`, `src/README.md`, `toolchain/README.md` | T0 | Byte-exact pipeline, gated by `make verify` |
| `upgrade_keyswap.md` | T1 | Signature gate solved offline + QEMU; HW pending |
| `host_xmd_bridge.md`, `qemu_howto.md`, `qemu_frmbuf_dma.md`, `build32_subsystem_map.md`, `vp_fpga_readback.md`, `vp_register_channel_analysis.md`, `ise10_guide.md`, `fpga_io/bram/bram_index.md` | T1 | Reproduced in one environment / runbooks / observed |
| `camera_reports/**` | T1 | Live-HW captures (observed; probe cmd recorded) |
| `build32_static_analysis.md`, `debug_interfaces.md`, `calibration_map.md`, `ssd_validation_analysis.md`, `xmlsocket_region_notes.md`, `upgrade_bypass_procedure.md`, `upgrade_install_analysis.md`, `fpga_io/fpga_decode_notes.md`, `boot_reconstruction_status.md`, `session_blocker_investigation.md` | T2 | Analysis / hypotheses / status logs — verify before acting |
| `attic/**` | T3 | Superseded experiments; never part of a build |

---

*Convention established 2026-12-27. See `CLAUDE.md` → "Truth tiers" for the short version.*
