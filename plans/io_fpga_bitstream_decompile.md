<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Decompiling the IO-FPGA Bitstream toward Human-Readable HDL

## Context

We want to "decompile" the RED ONE MX **IO-FPGA** bitstream (`fpga.bin`/`fpga.bit`,
XC4VFX100, Virtex-4 FX) back toward something human-readable, to (a) extract embedded
**BRAM tables** (calibration / coefficient / init data), (b) understand the **custom RED IP
register behavior** (the 5 histogram/waveform blocks) well enough to finish the QEMU device
models, and (c) recover a **structural netlist** (LUT primitives + routing) for the custom
logic.

**Reality check that shapes this plan (set expectations honestly):**

- There is **no tool that turns a Virtex-4 bitstream back into the original behavioral
  Verilog/VHDL**. Project X-Ray only covers 7-series/UltraScale, not Virtex-4. So "full
  readable RTL" is explicitly *out of scope* — the user confirmed this. The achievable output
  is: BRAM contents, a low-level structural netlist (LUTs/FF/DSP/routing), and register-level
  behavioral understanding derived by combining that netlist with firmware cross-reference.
- We **don't need to decompile the standard Xilinx soft-IP at all.** UARTs, IntC, IIC,
  EthernetLite, Central DMA, PLB, PPC405 are stock EDK pcores; their HDL ships with ISE 10.1/
  14.7 and their behavior is already captured in the reconstructed
  `/home/simukka/src/RED/r1mx_mmio/system.mhs` and the QEMU models. Bitstream RE effort should
  be spent **only on the custom RED blocks** (`0xe0080000`, `0xe00a0000`, `0xe0100000`,
  `0xe0120000`, `0xe0200000`) and any unidentified fabric.
- The bitstream is **unencrypted plaintext** (KEY = IDCODE `0x01EE4093`, Decryptor OFF), so
  all analysis is offline and needs **no hardware**.

Existing assets we build on:
- `firmware/reverse/build_32/extracted/fpga.bin` — 4,133,176-byte raw config (sync `0xAA995566`
  @ offset 0x55). Already analyzed in `re_reference.md` §21 (frame geometry, FAR layout, CTL).
- `firmware/tools/debit/Dockerfile` — containerized **Debit** (academic Virtex-2/4/5 bitstream
  RE tool), already set up headless with chip DB at `/usr/local/share/debit`.
- `re_reference.md` §6/§6b (`xparameters.h` core inventory), §21 (bitstream/frame analysis).
- `xsrc/` — 43 exact Xilinx driver sources; pairs with firmware register-access traces.

---

## Phase 0 — Confirm inputs & frame geometry (no new tooling)

1. Verify `fpga.bin` integrity and header against `re_reference.md` §21 (sync word offset,
   CTL=0x600, frame count). Confirm we use `.bin`/`.bit` (byte-identical per the readback notes).
2. Pin the **Virtex-4 frame model** from UG071 as already documented in §21: 41 × 32-bit words
   per frame, FAR fields (bit 22 top/bottom; bits 21:19 block type — `010` = BRAM data; bits
   18:14 row; 13:9 column; 5:0 minor). This is the index for everything below.

Output: a short `fpga_decode_notes.md` (or append to §21) fixing the exact frame stride and the
list of FAR block-type ranges, so the extractor and the netlist tool agree on addressing.

## Phase 1 — BRAM table extraction (highest value, most tractable)

BRAM contents are recoverable **directly from frame data** without a full netlist — this is the
single most reliable result and the most useful (calibration/coefficient/gamma tables).

1. Write `firmware/scripts/fpga_bram_extract.py`:
   - Parse the config packet stream (Type-1/Type-2 packets) to walk FDRI writes and track the
     current FAR, reusing the packet-walk logic outlined in `vp_fpga_readback.md` Method B and
     §21.
   - Select frames whose FAR **block type == `010`** (BRAM data), de-interleave the 41-word
     frames into the Virtex-4 BRAM bit mapping (per UG071 BRAM content ordering), and emit one
     binary blob per RAMB16 location.
   - Dump as raw `.bin` + a hex/`xxd`-style view, keyed by FAR (row/column).
2. Triage the extracted blobs: entropy scan + look for recognizable structure (ASCII strings,
   monotonic gamma ramps, 1-D/3-D LUT shapes, sensor-defect tables). Cross-reference addresses/
   sizes against firmware constants (use the `mcp__r1mx__search_firmware` / `search_notes`
   tools and `xparameters.h`).

Output: `firmware/reverse/build_32/fpga_io/bram/` blobs + a `bram_index.md` mapping FAR → size →
best-guess contents.

## Phase 2 — Structural netlist (Debit primary, TORC fallback)

Goal: a LUT/FF/DSP/routing netlist for the **custom regions only** (mask out the stock-pcore
area identified via the .mhs base addresses + block diagram).

1. **Build & run Debit** (already containerized):
   - `docker build -t debit firmware/tools/debit/` (one-time).
   - Run Debit's bitstream parser against `fpga.bin` with the Virtex-4/XC4VFX100 device DB,
     producing its low-level dump (configured LUT equations, used slices, routing PIPs). Capture
     into `firmware/reverse/build_32/fpga_io/netlist/`.
   - If the bundled DB lacks the exact `xc4vfx100ff1517` part, fall back to the closest FX-family
     entry for primitive/frame decode (LUT bits are family-consistent; only routing/IOB pinout
     differs).
2. **TORC fallback / cross-check** (`github.com/torc-isi/torc`): only open-source Virtex-4
   bitstream parser besides Debit; use it to independently extract BRAM/LUT/routing and to
   diff against Debit output where they disagree.
3. **Optional ground-truth via ISE 14.7** (last version with Virtex-4 support, available under
   `~/src/RED/Xilinx_ISE_DS_Lin_14.7_*`): `FPGA_Editor`/`xdl` can open the config for interactive
   frame inspection and to convert recovered structure toward XDL → (structural) Verilog. This is
   the only path that yields a synthesizable *structural* netlist, and it stays at LUT-primitive
   altitude — not behavioral RTL.

Output: structural netlist of the custom regions + a coverage note (what % of slices decoded,
where Debit/TORC disagree).

## Phase 3 — Custom-IP register behavior (netlist + firmware cross-reference)

This is where "human-readable" actually lands for the QEMU goal: not RTL, but a documented
register/behavior model per custom block.

1. For each custom base (`0xe0080000`, `0xe00a0000`, `0xe0100000`, `0xe0120000`, `0xe0200000`):
   - Pull every firmware access to that window (the existing lockstep/MMIO-capture tooling and
     `search_firmware`), building the observed register map (offsets, read/write semantics,
     bit fields toggled around histogram capture).
   - Correlate with the Phase 2 netlist for that fabric region (which BRAMs/DSP48s/counters the
     block's decoded address logic feeds) to explain *what* each register drives.
2. Write up each block as a register-map + behavior doc (the same altitude as
   `plans/qemu_xilinx_drivers.md` already uses), feeding directly into the QEMU device models.

Output: `plans/` (or `re_reference.md` §) register/behavior docs for the 5 custom blocks,
suitable for implementing/finishing their QEMU models.

---

## What this does NOT produce (explicit non-goals)

- Original behavioral Verilog/VHDL — not recoverable for Virtex-4; user confirmed out of scope.
- Anything for the **VP-FPGA** — its bitstream isn't extracted yet (separate JTAG-readback
  effort in `vp_fpga_readback.md`); this plan is IO-FPGA only.
- Re-decompiling stock Xilinx pcores — already known via `system.mhs` + ISE-shipped HDL.

## Verification

1. **BRAM (Phase 1):** round-trip sanity — re-pack an extracted BRAM blob into frame bits and
   byte-compare to the original frames for that FAR (must be identical). Validate at least one
   blob semantically (e.g. a gamma ramp is monotonic; a string table contains known firmware
   strings).
2. **Netlist (Phase 2):** decode a region containing a **known stock pcore** (e.g. the UartLite
   slice area) and confirm the recovered primitive structure is consistent with that core's
   known HDL — this proves the decode pipeline before trusting it on custom logic. Cross-check
   Debit vs TORC agreement.
3. **Register model (Phase 3):** drive the corresponding QEMU custom-IP model against firmware
   in `qemu_boot.sh` and confirm the histogram/waveform read paths behave as the recovered
   register map predicts (no unmodeled-read divergence in `lockstep_diff.py`).

## Open decisions / risks

- Debit's Virtex-4 DB completeness for the exact FX100 part is unverified — Phase 2 step 1 will
  reveal whether we need the ISE 14.7 ground-truth path sooner.
- Routing recovery is the least reliable layer; BRAM (Phase 1) and register behavior (Phase 3)
  are where the durable value is, so they're sequenced first/last and don't block on full
  routing decode.