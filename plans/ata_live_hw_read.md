<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Plan — Live-HW read of the ATA/SATA register decode (read-only, operator-gated)

**Goal:** settle the `0x1F0`/`0x3F6` decode contradiction (see
`firmware/reverse/build_32/boot_reconstruction_status.md`, 2026-06-20 ATA section) by reading
the *live camera's* ATA driver state over JTAG, and capture the real "idle / empty-bay" register
values so the QEMU model is faithful (not guessed).

Boot in QEMU currently stalls because the ATA host adapter is unmodeled: the firmware polls the
**bare legacy ports `0x1F0`/`0x3F6`/`0x1F7`** (confirmed un-rebased in the live QEMU image), which
land on the low exception-vector DRAM page and return code bytes. We must know whether the real
board (a) decodes those CPU-physical legacy addresses to the controller, or (b) rebases the table
(`0xe0ba64`) to a PCI-I/O window via the SATA controller's BAR in vendor `sysAtaInit`.

## What we already know (from QEMU + static RE)
- Driver = VxWorks ataDrv; `ataPiWait` = `FUN_000206bc`; reset/probe = `FUN_0001f8f0` (has a
  tick-timeout, `taskDelay(sysClkRate/10)` × budget `*(0x108e9dc)`, waiting BSY clear).
- Per-controller struct base `0x108e6a0`, stride `0x430`. Register pointers (ctrl 0):
  - `0x108ea04` = cmd-block base (Data),  `…+1..+7` = Feat/SecCnt/LBA*3/Device/`0x108ea24`=Status
  - `0x108ea2c`/`0x108ea30` = control-block base (AltStatus / DevControl)
  - `0x108ea3c` = DMA region;  `0x108e9d4` = present-flag;  `0x108e9dc` = probe timeout budget
- Resource table (static defaults): `0xe0ba64`=`0x1F0`, `0xe0ba68`=`0x3F6`, `0xe0ba6c`=`0x1F7`.
- SATA link status is read via `FUN_0000a6ec` (jump-table accessor) at
  `SCRbase(*(0xe9c928 + ctrl*4)) + ctrl*0x80 + 0x140`; the hot-plug loops bail when
  `(SStatus & 0xf0f) != 0x103` (DET=3 present+comm, SPD=1). DET=0 ⇒ empty bay.
- `tSataMon` task does the hot-plug monitoring; `"ataDrv: Calling sysAtaInit (if present)"`.

## Transport & constraints
- Host → XMD GDB stub on `:2345` (VBox natpf → VM `:1234`) → `rsp.py` (read-only, HW breakpoints
  only). Runbook: `firmware/reverse/build_32/host_xmd_bridge.md`. Channel-B fallback:
  `xmd_rpc.py`/`xmd_agent.tcl`.
- **Idle-read limits (memory):** at idle, XMD reads GPRs + mapped DRAM only — **not** peripheral
  MMIO, SPRs, or `.text` (address-map gating; NOR-not-mapped-at-idle). So:
  - The RAM **tables/structs** (`0xe0ba64…`, `0x108e6a0…`) are readable at idle → gives us the
    register *pointers* and whether they're rebased (a-vs-b answer).
  - The actual **MMIO status** at those pointers may NOT be readable at idle → needs a HW
    breakpoint in `ataPiWait`/`FUN_0001f8f0` so the read happens in-context, or sampling while
    `tSataMon` runs.
- **Do not disrupt recording** (memory): arm breakpoints while idle; never halt during an active
  record. Single script, VM+XMD preflight gating, confirm-then-verify operator checkpoints
  (pattern: `upgrade_bypass_test.py`).

## Procedure — `firmware/scripts/ata_probe_live.py` (to be written)
Read-only, two media states. All firmware addresses are **runtime** (= file + 0x10000 already, or
logical globals read directly). Operator checkpoints in *italics*.

0. **Preflight (gate, abort on fail):** VM `r1mx_32` running; `natpf1 xmdgdb` present; `rsp.py`
   connects to `:2345`; confirm core is halted/idle and *operator confirms camera is NOT recording*.
1. **Pass A — media ATTACHED.** *Operator inserts CF/SATA media, camera idle.*
   1a. Read resource table `0xe0ba64..0xe0bad0` (8×`0x64` stride) → real cmd/ctrl/dma bases.
   1b. Read ctrl-0 struct register pointers `0x108ea04..0x108ea44`, `0x108e9d4` (present-flag),
       `0x108e9dc` (timeout), `0x108ea38`. → **decides (a) vs (b):** if pointers ≫ `0x1000`
       (e.g. PCI-I/O window) ⇒ (b) rebased; if still `0x1F0/0x3F6` ⇒ (a) low-decode.
   1c. Read SCR base `*(0xe9c928 + 0)` and `SStatus = base+0x140` → expect DET/SPD = `0x1x3`.
   1d. **MMIO status (breakpoint-driven):** set a HW bp at `ataPiWait` entry (runtime `0x306bc`)
       *while idle*; *operator triggers a storage access (or wait for `tSataMon` poll)*; on hit,
       read `[0x108ea2c]` then the byte at that address (AltStatus) and `[0x108ea24]` (Status).
       Record the live "drive present, ready" value (expect `0x50` = DRDY|DSC).
2. **Pass B — media REMOVED.** *Operator ejects media, camera idle.* Repeat 1a–1d. Record the
   **empty-bay** values: SStatus DET (expect 0), AltStatus/Status (expect `0xFF`/`0x7F` floating or
   a defined controller value), present-flag, and whether `FUN_0001f8f0` times out.
3. **Report:** emit JSON+md to `firmware/reverse/build_32/camera_reports/cam-working-01/` with: the
   register pointers (a/b verdict), idle vs present vs empty status bytes, SCR values. This is the
   ground truth the QEMU model must reproduce.

## Decision output
- If (a): overlay the ATA model at the low legacy addresses (validate the prototype below).
- If (b): add the SATA controller as a PCI function with the BAR layout the live pointers reveal,
  so `sysAtaInit` rebases + probes against it; model returns the captured empty-bay status.
- Either way, the captured **empty-bay** status bytes define what the model returns with no media.