<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Plan: Preservation backup of RED ONE MX internal-flash ("ROM") calibration & identity data

## Context

Back up everything on the working camera's **internal flash** (`/tffs0`, the TrueFFS volume
on the 128 MB NOR) that is **per-camera and not reconstructable from the firmware image**,
so it survives a NOR failure or factory reset. This is *preservation*, not live-state
capture: the on-FPGA Cal RAM (reloaded from these files at boot) and removable CF/SD cards
(already safe) are out of scope.

**Target:** working camera `cam-working-01` — read-only discipline (no `rst`, no long idle
halt, no persistent writes; hardware breakpoints only).

**Irreplaceable files on `/tffs0`:**

| File | Why it matters |
|------|----------------|
| `user.cal.gz` | User / black-shading calibration (FPN map), gzip |
| `.devhw` | Device hardware descriptor — board revs, serials |
| `vpfpga_top.bin` | VP-FPGA bitstream (otherwise sealed in the RSA-signed `redone.2`) |
| `vpregs/vpfpga.regs` | VP-FPGA register calibration values |
| factory cal header | "Reading header from factory calibration data … from flash", keyed to imager serial |
| `safemode.txt`, `log.txt`, `altshell` (if present) | Boot/recovery state |

### The two hard problems (both surfaced during research)

1. **Connectivity is the linchpin.** Every remote service rides the **XEmacLite 10/100
   Ethernet MAC in the CPU FPGA** (`0xe1020000`, "host TAP for WDB UDP",
   `re_reference.md:682,2555`):
   - **WDB** — UDP `17185`, **no auth**, always-on; mem r/w, regs, breakpoints, function-call
     injection. Transport `wdbEndPktDevInit`/`WDB_COMM_END=5` (`debug_interfaces.md:38`).
   - **GPDB/Connection** — TCP (~`49152`), **authenticated** (`Connection::Authenticate`
     `0x001157FC`, manufacturing PASSWORD.ADMIN/USER); dispatcher `ProcessRxMessage`
     `0x0011EBC4`; commands incl. **`GET_FILE` (`0xEA06B0`) → `Connection::ReadAnyFile`**,
     which reads *any* file via the running TFFS driver (`re_reference.md:2261`).

   **USB Type-B is NOT a network path.** The NET2280 (audio_pci board) is a USB *peripheral*
   controller → camera enumerates as a **CDC-ACM serial** device only (`testUsbCDC_ACM`).
   There is **no USB-Ethernet gadget** (no RNDIS/CDC-ECM/usbEnet in the firmware). Type-B
   yields a VxWorks shell, gated by `DEBUG.USB.CONNECTION`, which can only be set via WDB or
   the param API — both of which need the network first (chicken-and-egg). Type-A is the USB
   *host* port for upgrade media (`/usbd0`). (See memory `camera-remote-access-transports`.)

2. **Raw NOR isn't readable at idle.** `0xF0000000` faults / reads zero cold — *not* a TLB
   issue (the BSP runs **MMU-disabled, flat physical**, `re_reference.md:585`) but EBC-bank /
   FPGA-window gating; the flash only presents during active TFFS access. So a raw image
   needs a breakpoint where the window is live. **`GET_FILE`/`ReadAnyFile` and the shell
   `copy` path both sidestep this entirely** (the running TFFS driver does the read).

---

## Recommended approach — connectivity first, then file-level pull

Lead with **file-level extraction** over the network (clean files, no NOR gate, no TFFS
decoder). Keep the raw NOR image as a byte-exact fallback only if file-level access can't be
established.

### Phase 0 — Establish connectivity (the current unknown; mostly research)

- **Locate the physical Ethernet port.** Trace the XEmacLite MAC (`0xe1020000`, in the CPU
  FPGA) MII → PHY → magnetics → connector using `components/cpu_io_board/bom.csv` (and the
  other board BOMs) + the cpu_io_board datasheets; identify the Ethernet PHY part and which
  external connector it lands on. Confirm whether it's a standard RJ45 or a pin on a
  proprietary connector needing a breakout.
- **Confirm the Type-B serial path** as a parallel option: verify the camera enumerates as
  CDC-ACM (`/dev/ttyACM0`, VID:PID `1c56:5232`) on Linux, and check whether the shell can be
  enabled **without** the network (hidden engineering menu / `altshell`) — research only;
  current evidence says no non-network enable exists.
- **Decision gate:**
  - Ethernet reachable → Phase 1 (network).
  - Only serial reachable + a way to enable the shell → shell-copy path (Phase 2B).
  - Neither → fall back to JTAG raw NOR (Phase 2C).

### Phase 1 — Bring up the link and verify WDB (network path)

- Host side (you run; needs sudo) on the iface wired to the camera, leaving the normal LAN
  untouched:
  ```
  ! sudo ip addr add 192.168.0.1/24 dev <iface>
  ```
  Camera ignores ICMP — confirm via `ip neigh` (ARP) or by running the probe.
- Verify the agent + the live==static address assumption:
  ```
  python3 firmware/scripts/wdb_probe.py                          # connect + info
  python3 firmware/scripts/wdb_probe.py --read 0xE9C4BC --len 16 # expect 0x00004321
  ```

### Phase 2 — Pull the files

**2A — Primary: `GET_FILE` / `ReadAnyFile` over the GPDB/Connection protocol.**
- Write a small client for the Connection protocol (study
  `src/xmlsocket/.../0x0011ebc4_FUN_0011ebc4.c` dispatcher + `Connection::Authenticate`
  `0x001157FC`): authenticate (manufacturing PASSWORD.ADMIN/USER), then issue `GET_FILE`
  (`0xEA06B0`) for each `/tffs0` path. The running TFFS driver serves the bytes — no NOR
  gate, no decoder. Enumerate `/tffs0` first (directory list command if present; else pull
  the known file list above plus a scan for the factory-cal path).
- Cross-check auth creds: `SYSTEM.MANUFACTURING.PASSWORD.*` (may be derivable / already
  known from prior RE).

**2B — Alternative: VxWorks shell `copy` (if GET_FILE auth is a blocker).**
- Enable the shell: WDB `MEM_WRITE` to set `DEBUG.USB.CONNECTION=1` →
  `UiUsbSerial::runTargetShell()` (one transient write; **revert to 0 after**). Requires the
  gated, currently-**unverified** MEM_WRITE in `wdb_probe.py` — verify its wire format on the
  **bench unit** first, never first-touch on `cam-working-01`.
- Open `/dev/ttyACM0`; `ll`/`cd` `/tffs0`; `copy "/tffs0/<file>" "/ata00:1/backup/<file>"`
  onto a removable CF card; power off; read the card on host.
- Alternatively use WDB **function-call injection** to call `ReadAnyFile`/`copy` directly
  (needs a FUNC_CALL extension to `wdb_probe.py`).

**2C — Fallback: raw NOR image + offline TFFS decode** (only if file-level access fails).
- Resolve the NOR access gate: find the TFFS/EBC flash-read routine (`mcp__r1mx__search_firmware`,
  `find_xrefs.py`, references to `0xF000xxxx` / `tffsRawio`), set a **hardware** breakpoint
  where the flash window is live, and dump from the halted context via JTAG `xmd_dump.tcl`
  `dumpmem` (watchdog is masked under debug mode → long halt safe). Determine whether one
  EBC window exposes the full 128 MB or only a segment (stitch segments if so).
- Decode offline with a new `firmware/scripts/tffs_extract.py` (TrueFFS FTL → file tree →
  extract `user.cal.gz`, `.devhw`, `vpfpga_top.bin`, `vpregs/vpfpga.regs`, manifest with
  sha256). Lean on `analyze_build.py` extraction patterns; gunzip `user.cal.gz`.

### Phase 3 — Store, document, verify

- Save recovered files (+ raw images if produced) under
  `firmware/reverse/build_32/camera_reports/cam-working-01/`, with a `flash_backup.md`
  noting capture date, transport used, file inventory, and sha256s.
- Update `calibration_map.md` with the confirmed on-flash file list (correcting the
  `sensor.cal` vs `user.cal.gz` note — `user.cal.gz` is the internal-flash cal).

---

## Constraints / risks

- **Connectivity is unproven.** WDB framing is validated but never run against the camera
  (host has been on the wrong subnet); the physical Ethernet port location is unconfirmed.
  Type-B USB cannot substitute (no USB-net gadget). Phase 0 must resolve this before anything
  downstream is actionable.
- **GET_FILE needs auth** — depends on having/deriving the manufacturing password; if not,
  fall to 2B.
- **Read-only on the working camera** (`jtag-readonly-constraint`, `host-xmd-bridge`): no
  `rst`/`mwr`/`rwr`, no breakpoints left set, no long idle halt. 2A is fully read-only; 2B
  uses one transient, reverted write (verify on bench first); 2C halts only at a breakpoint
  under watchdog-masked debug mode.
- **NOR idle-read gate** (`nor-flash-not-mapped-at-idle`) and **TFFS/FTL decoder effort**
  apply only to the 2C fallback — both avoided by 2A/2B.

## Verification

- `wdb_probe.py --read 0xE9C4BC` returns `0x00004321` (live WDB link sane).
- Phase 0: a concrete, reachable transport identified (Ethernet connector located, or
  CDC-ACM `/dev/ttyACM0` enumerated with a viable shell-enable).
- Recovered files have non-zero sizes; `user.cal.gz` gunzips cleanly; `.devhw` parses to
  plausible serial/board fields; `vpfpga_top.bin` matches a Virtex bitstream sync pattern.
- If multiple paths used, files compare byte-identical across them (e.g. GET_FILE vs shell
  copy, or vs offline TFFS extraction) — validates the method.