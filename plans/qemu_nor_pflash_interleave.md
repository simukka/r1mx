<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Plan: Emulate the RED ONE MX NOR flash in QEMU — add interleave to `pflash_cfi02`

## Context

The QEMU machine `r1mx-virtex4` models NOR at `0xf0000000` as a pure stub
(`hw/ppc/r1mx_virtex4.c:135-149`): reads return `0xFF`, writes discarded, no CFI state
machine, no backing. So the firmware's upgrade→flash path (`"Programming the VxWorks flash
area…"`, the TFFS MTD erase/program/verify) can't run — writes vanish, the post-program
verify reads `0xFF`, and nothing persists.

**Goal:** model the NOR faithfully so the erase/program/verify path executes and the written
bytes are inspectable in a file-backed store.

**Hardware (confirmed):** 2× **Spansion S29GL512N10FFI01** at `0xf0000000` — 512 Mb (64 MB)
each, ×16, **AMD/Spansion command set**, two chips **interleaved** onto the PPC405's 32-bit
EBC/PLB bus → 128 MB window.

**Approach (decided):** the GL512N speaks the **AMD command set**, which only
`pflash_cfi02` implements (cfi01 is Intel). cfi02 has the AMD unlock/program/erase/autoselect/
CFI logic but **no interleave support** (`pflash_cfi02.c:31`; only `width` + alias `mappings`).
cfi01 has the interleave/width plumbing (`bank_width`/`device_width`/`max_device_width` + lane
replication) but the wrong command set. **We port cfi01's interleave machinery into cfi02** —
the smaller, lower-risk change — keeping cfi02's tested AMD FSM intact. (Clean, potentially
upstreamable: it gives cfi02 the same width model cfi01 already exposes.)

### Out of scope (decided earlier)
- **DDR2 RAM** — 4× D9GHK = 256 MB = QEMU's `default_ram_size`; already flat-modeled, devices/
  controller never need emulation. (3× D9HNW are FPGA-side video memory.)
- **`.text` relocation** (0x10040/0x10180) — emergent from cold-boot, abstracted by `--reloc`,
  must not be hardcoded. Only relevant to a faithful boot-from-flash, which this doesn't do.

## Implementation

### Step 1 — Capture the authoritative CFI + autoselect from the live MTD (oracle)

The TFFS MTD only mounts if the CFI query, autoselect IDs, and unlock addresses match what the
real interleaved pair presents on the 32-bit bus. Over the JTAG bridge, breakpoint the MTD
identify/CFI path and record: the CFI query table (effective geometry — erase-block regions,
sector size, total), the manufacturer + 3-cycle device IDs, and the unlock-cycle addresses.
This rides the same NOR-access constraint as the flash dump (window gated at idle → needs a
breakpoint in the flash path; memory `nor-flash-not-mapped-at-idle`). Cross-check the
S29GL512N datasheet (expected, to validate not trust: mfr `0x0001`; device id `0x227E/0x2222/
0x2201`; per-device 128 KB sectors → 256 KB effective across the 32-bit interleave; 512 erase
units over 128 MB; AMD unlock `0x555`/`0x2AA`). This capture is what every cfi02 property below
is tuned against.

### Step 2 — Add interleave/width support to `pflash_cfi02`

In `~/src/qemu-r1mx/hw/block/pflash_cfi02.c` (+ `include/hw/block/flash.h`), port from cfi01:

- **New fields/props:** `bank-width` (total bus width, bytes), `device-width` (each chip's
  native width), `max-device-width`. Keep `width` working as an alias of `bank-width` for
  backward compat (default `device-width = bank-width` → current single-device behavior).
- **CFI query replication:** mirror `pflash_cfi_query()` (`pflash_cfi01.c:139-195`) — adjust the
  incoming offset by `>> (ctz32(bank_width) + ctz32(max_device_width) - ctz32(device_width))`
  and replicate the single-device byte across each device lane (`deposit32` loop). Apply in
  cfi02's CFI-read branch.
- **Device-ID (autoselect) replication:** mirror `pflash_devid_query()` so the AMD autoselect
  reads return the ID on each lane (e.g. `0x0001` mfr → `0x00010001` on a 32-bit bank).
- **Command-address decoding:** scale the AMD unlock/program/erase command addresses
  (`unlock_addr0/1`, the `0x555`/`0x2AA` checks at `pflash_cfi02.c:472-506`) for the
  device-vs-bank width, same shift as the CFI offset, so unlock cycles are recognized on the
  interleaved bus.
- **Program/erase storage:** writes hit all device lanes of the 32-bit word in lockstep
  (identical chips), so `pfl->storage` stays linear; ensure the program/erase paths operate at
  `bank_width` granularity and sector size = device-sector × (bank_width/device_width).
- **Register helper:** extend `pflash_cfi02_register()` (or add a variant) to take
  `bank_width`/`device_width`/`max_device_width` instead of just `width`.

> Note cfi02's existing limitation (`:31`) is about not modeling independent per-chip state —
> fine here, the two GL512N are identical and programmed together, so lane replication +
> linear storage is faithful.

### Step 3 — Wire it into the machine

In `hw/ppc/r1mx_virtex4.c`: delete `nor_flash_*` (135-149) and its mapping; `#include
"hw/block/flash.h"` and instantiate the extended cfi02 at `NOR_FLASH_BASE`:
`bank-width=4, device-width=2, max-device-width=2`, AMD ids/unlock from Step 1, `big-endian=1`
(PPC405 BE), `sector-length`/`num-blocks` for the 128 MB total, backing via
`-drive if=pflash,format=raw,file=…` (`drive_get(IF_PFLASH, 0, 0)`).

### Step 4 — Backing contents per goal
- **Clean program/erase test (first):** 128 MB of `0xFF`. Verifies erase→program→verify
  persists, no dependency on a real TFFS volume.
- **Faithful test (later):** seed the real `/tffs0` NOR image (needs the separate live-NOR
  dump) so TFFS mounts and the full upgrade can run end-to-end.

### Step 5 — Build, boot-probe, and drive the write path
- Rebuild (`make -C build`), `qemu_boot.sh`; confirm the CFI probe returns coherent
  geometry (no TFFS "flash geometry mismatch") and boot doesn't regress (the kernelInit boot
  blocker is unrelated; just check the probe).
- Boot blocker prevents reaching `SmartUpgrade` organically, so exercise the write path via
  `rsp.py`/gdbstub: locate the program/erase entry (`FUN_000a8bdc`/`FUN_000aa840`, module
  `0xA8000–0xB0000`, and the TFFS MTD word-program/sector-erase via `"Error programming flash"`
  xrefs), stage a source buffer + target offset, set PC/args (QEMU coords = reloc 0), run to
  return, then **inspect the pflash backing file** on the host.

## Verification
- Boot serial: clean CFI probe, no geometry mismatch; live-captured CFI/IDs (Step 1) match what
  the model returns to the MTD.
- gdbstub erase→program→read-back: backing file shows programmed bytes; sector-erase returns
  the region to `0xFF`; the firmware's own verify read-back **passes** where it previously
  failed against the stub.
- Unit-test the cfi02 interleave change directly (qtest or a small AMD command-sequence script)
  for `bank-width=4, device-width=2`: CFI + autoselect lane replication, unlock-address scaling.
- (Stretch) with the real TFFS image seeded, TFFS mounts and a dir-list / `ReadAnyFile` works.

## Risks / open items
- **CFI/ID/address-scaling mismatch** is the main risk — the MTD may reject geometry that
  doesn't match the real 32-bit-bus presentation. Step 1's live capture is the oracle; iterate
  the props and the offset-shift math against it.
- **cfi02 surgery** touches the command FSM's address decode — keep the single-device path
  (`device-width == bank-width`) byte-identical so existing cfi02 users/tests don't regress; add
  qtest coverage.
- **Boot blocker** gates an organic end-to-end run; Step 5's direct-drive sidesteps it. PPC405
  I-cache is irrelevant (we touch data/flash, not code).
- Secondary CFI flash `0xFE000000` and boot ROM `0xffff0000` remain stubbed — out of scope.

## Critical files
- `~/src/qemu-r1mx/hw/block/pflash_cfi02.c`, `include/hw/block/flash.h` — port interleave/width
  fields + CFI/ID replication + address scaling; extend the register helper.
- `~/src/qemu-r1mx/hw/block/pflash_cfi01.c` — reference for the port (`pflash_cfi_query`
  `:139-195`, `pflash_devid_query`, `device_width`/`bank_width`/`max_device_width`).
- `~/src/qemu-r1mx/hw/ppc/r1mx_virtex4.c` — replace stub with the extended cfi02 + `-drive` wiring.
- `firmware/scripts/` — CFI-capture helper for Step 1 (reuse `mmio_trace.py`/`lockstep_diff.py`);
  `rsp.py` to drive the flash routine in Step 5.
- Contribute on the `r1mx` branch (CLAUDE.md "Contributing Changes to QEMU Fork").