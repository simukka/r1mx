<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Status LCD activity in the QEMU `--gui` emulator

## Context

When the firmware boots far enough to print:

```
initialized 1 frametimer devices
... Initializing IIC device(s)...  Found and initialized 1 IIC devices
... Initializing I2C GPIO driver...  Found and initialized 3 I2C GPIO device(s)
```

the next thing the camera does is "Initializing the status display…", which should
light up the body-mounted **status LCD**. In the `--gui` emulator that LCD is shown by
`StatusLCDWidget`, but it currently stays on its placeholder — nothing is wired to drive it.

**Corrected hardware understanding (this matters):** the status LCD path in `re_reference.md
§23.2` is stale on two counts — wrong transport *and* wrong CPLD. The real topology is:

```
PPC405 → XPS IIC (0xe0800000) → PCA9698 @0x20 (OP0–OP4) → XCR3032XL CPLD (UI board) → status LCD
```

- The firmware drives the LCD by **bit-banging the PCA9698 GPIO expander @ 7-bit `0x20`** over the
  XPS IIC bus — writing its Output-Port registers OP0–OP4 (`0x08`–`0x0C`). The PCA9698 is one of
  the three `/i2cgpio/{0,1,2}` nodes the firmware enumerates. Confirmed by the QEMU model comments
  (`hw/gpio/pca9698.c:1-10`, `hw/ppc/r1mx_virtex4.c:1140-1148`) and the project memory note
  ("status-display fix; corrects §23.2 NOT CPLD/SPI").
- The CPLD between the expander and the LCD is the UI-board **XCR3032XL** (CoolRunner **XPLA3**,
  32 MC, JTAG IDCODE `0480c093`; `debug_interfaces.md:277`) — **not** the XC2C256 that §23.2
  names. The XC2C256 (`16d4a093`) is a *different* CPLD on the **cpu_io_board** doing
  power/reset/config sequencing (the `IoCpldGpio` MMIO path), unrelated to the LCD data path.
- **The XCR3032XL is read-protected** (JTAG readback FAILED, `INFO:2488`). We cannot extract its
  logic, so the exact PCA9698-pin → LCD-signal transform must be recovered **behaviorally** (see
  Phase 2), by correlating the captured `0x20` sequence with what a real camera's LCD displays.

**Why nothing shows today — two gaps:**

1. **The PCA9698 model is inert.** `pca9698_send()` (`hw/gpio/pca9698.c:137`) just stores the
   OP bytes in a register file. It never decodes the bit-bang sequence and emits nothing.
2. **Port 17186 carries the wrong data in the wrong format.** The bridge on `:17186`
   (`hw/ppc/r1mx_virtex4.c:218-315`, `fpga_catchall_ops`) forwards `RFPG` records = raw MMIO
   writes in the FPGA range `0xe0000000–0xe3ffffff`. LCD traffic does **not** go through FPGA
   MMIO — it goes through the I²C model to the PCA9698. And `StatusLCDWidget`
   (`toolkit/gui/widgets/status_lcd.py:31`) expects `RLCD` pixel frames, so it rejects the
   `RFPG` stream on a magic mismatch (`status_lcd.py:179-181`) and shows the placeholder.

**Rendering the actual LCD image requires RE we don't yet have:** which PCA9698 output pins map
to the LCD controller's clock/data/CS/reset lines (vs. the four front buttons), and what the LCD
controller chip is. §23.2's pinout was tied to the wrong (CPLD/SPI) theory. The way to get that
information is to **capture and decode the `0x20` write sequence** during status-display init.

**Approach (user-selected): phased, capture via QEMU logging.** Phase 1 builds the I²C traffic
view, which doubles as the RE capture tool. Phase 2 uses Phase 1's findings to render pixels.

---

## Phase 0 — Correct the stale documentation

- `firmware/reverse/build_32/re_reference.md §23.2` ("StatusLCD - Small Body-Mounted Display"):
  replace the `PPC405 → IoCpldGpio → XC2C256 → SPI → LCD` hardware path (lines ~3610, 3639-3642,
  3668-3686) with the corrected `PPC405 → XPS IIC (0xe0800000) → PCA9698 @0x20 (OP0–OP4) →
  XCR3032XL CPLD (UI board, read-protected) → LCD` path. Two corrections: (1) the transport is
  I²C bit-bang, not CPLD-MMIO SPI; (2) the CPLD is the UI-board **XCR3032XL** (XPLA3,
  `0480c093`), not the **XC2C256** — the XC2C256 (`16d4a093`) is the cpu_io_board power/reset CPLD
  on the unrelated `IoCpldGpio` MMIO path. Keep the firmware symbol table (`StatusLCD`,
  `UpdateStatusLCD`, `LcdManager`, `ConfigureLCD`) — those are still valid.
- Update the project memory note so §23.2 and memory agree.

## Phase 1 — I²C traffic view for the status LCD (buildable now)

Goal: show, live in the GUI, exactly the decoded I²C transactions to the LCD's expander (`0x20`)
as the firmware initializes and updates the display. This is the diagnostic the user asked for
*and* the ground-truth capture used to drive Phase 2.

**QEMU (`~/src/qemu-r1mx`, branch `r1mx`):**

- Instrument the PCA9698 model (`hw/gpio/pca9698.c`) to assemble a *transaction* across the
  existing `pca9698_event`/`pca9698_send`/`pca9698_recv` callbacks: on `I2C_START_SEND` begin a
  record, capture the command byte (ptr + AI), accumulate data bytes, and on `I2C_FINISH` emit a
  decoded record: `{ts, slave=0x20, R/W, start_ptr, register-name (OP0..OP4/IOC/etc. via the
  existing `PCA9698_*_BASE` constants), raw bytes, per-pin bit decode}`.
- Emit each record on a TCP side-channel. Reuse the existing non-blocking
  bridge plumbing in `r1mx_virtex4.c` (`lcd_bridge_init`/`lcd_bridge_accept`/`lcd_bridge_send`,
  lines 236-315) rather than writing a new socket: repurpose port **17186** as the single
  "status-LCD channel" and add a new record `magic = b'RI2C'` (variable length) alongside the
  future `RLCD`. Expose a small machine-side hook (e.g. `r1mx_status_lcd_i2c_log(...)`) that the
  PCA9698 model calls; keep the model decoupled with a weak/extern hook so `pca9698.c` stays a
  generic device. Retire the misleading `RFPG`-on-17186 forwarding (move that register-write
  debug onto the activity broker `:17187` where the `RDEV` device taps already live, or drop it).

**GUI (`toolkit/`):**

- `toolkit/gui/widgets/status_lcd.py`: in `LcdReceiverThread._read_frames`, **demux on magic** —
  route `RLCD` to the existing framebuffer path (`set_frame`) and `RI2C` to a new
  `i2c_record_received` signal. Add a small traffic-log sub-panel inside `StatusLCDWidget`
  (a scrolling list: timestamp, R/W, register, value, changed-bit decode) shown beside/under the
  rendered area so "the i2c traffic for just the status LCD" sits next to "the actual output".
- `toolkit/gui/emulator/monitor.py`: the widget is already instantiated and laid out
  (`monitor.py:160,164`); no broker re-wiring needed because the LCD channel is self-contained on
  `:17186`. Confirm the new sub-panel fits the existing right-hand splitter layout.

**Deliverable:** boot with `--gui`, reach "Initializing the status display…", and watch the
decoded `0x20` OP-register writes stream into the GUI. This capture is the input to Phase 2.

## Phase 2 — Render the actual LCD output (gated on Phase 1 capture)

1. **RE the pin map + controller, behaviorally (the XCR3032XL is read-protected, so its netlist
   is unavailable):** from the Phase 1 `0x20` capture, identify which PCA9698 output pins toggle
   as clock / data / CS / reset / backlight and reconstruct the words the CPLD forwards to the LCD;
   identify the LCD controller chip and command set. Because the CPLD transform can't be read out,
   **correlate against ground truth**: drive known states on a working camera (via the JTAG/XMD
   bridge) and observe what the physical LCD shows for each captured `0x20` sequence. Cross-
   reference the firmware `StatusLCD`/`LcdManager`/`UpdateStatusLCD` routines (resolve addresses
   via the symtab method in memory). Record the recovered pin map + protocol in §23.2.
   - Risk: if the CPLD does nontrivial framebuffer/state work of its own, a faithful pixel render
     may require modeling the CPLD's behavior empirically rather than a simple bit-bang→pixel map.
2. **Decode → framebuffer:** add a bit-bang decoder (in `pca9698.c` or a small helper it calls)
   that maintains a pixel (or character) buffer from the reconstructed controller writes.
3. **Emit `RLCD` frames** (`display = DISPLAY_STATUS = 0`, an appropriate `pixfmt`) on port 17186
   via the same bridge. `StatusLCDWidget.set_frame` / `LcdFrame.to_qimage`
   (`status_lcd.py:64-100,312-316`) already render this with no further GUI work.
4. Validate the rendered content against `UpdateStatusLCD` output / the splash sequence.

---

## Critical files

- `~/src/qemu-r1mx/hw/gpio/pca9698.c` — add transaction assembly + decode + log hook.
- `~/src/qemu-r1mx/hw/ppc/r1mx_virtex4.c` — repurpose the `:17186` bridge as the LCD channel
  (`RI2C` now, `RLCD` in Phase 2); add the machine-side log hook; retire `RFPG`-on-17186.
- `toolkit/gui/widgets/status_lcd.py` — magic demux + I²C traffic sub-panel.
- `toolkit/gui/emulator/monitor.py` — layout confirmation only.
- `firmware/reverse/build_32/re_reference.md` §23.2 — correct the transport (Phase 0).
- `firmware/scripts/qemu_boot.sh` — `--gui` launcher (`launch_gui`, lines 92-99); no change
  expected, used for verification.

## Verification

1. Build the fork: `cd ~/src/qemu-r1mx/build && make -j$(nproc)`.
2. Launch with GUI on the image that actually boots to the I2C-GPIO message (per project memory
   the **original** `software.bin` boots; the patched `.r1mx.bin` dead-spins):
   `firmware/scripts/qemu_boot.sh --gui` (the GUI is `python3 -m toolkit.gui.emulator.monitor`).
3. **Phase 1 pass:** as the serial log prints "Found and initialized 3 I2C GPIO device(s)" →
   "Initializing the status display…", the GUI's status-LCD traffic panel shows decoded `0x20`
   OP-register writes (no longer a magic-mismatch disconnect). Save the sequence as the Phase 2
   capture.
4. **Phase 2 pass:** the `StatusLCDWidget` framebuffer renders recognizable status-display content
   (text/glyphs) matching `UpdateStatusLCD`, instead of the placeholder.
5. Sanity: confirm the activity broker (`:17187`) and UART monitor still work (no regression from
   retiring `RFPG`-on-17186).