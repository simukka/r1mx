<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Working-Camera JTAG Analysis Plan — capture live device behavior to finish QEMU

## Context & goal

The broken bench unit can't reveal device interactions: with the audio_pci and sensor
boards removed, every task blocks on those devices, the VxWorks ready queue stays empty, and
the kernel sits in its idle loop forever (`FUN_005aaf5c`, see
[[test-unit-bootloop-cause]]). A **complete, working camera** boots fully and *exercises every
peripheral* — so it's the only place to capture the live MMIO/IRQ behavior we need to scaffold
the remaining QEMU device models (`audio_pci`, `sensor`, and to validate DMA/PCI/histogram/timer)
and reproduce a healthy boot in `r1mx-virtex4`.

This plan is the SOP for a hardware session on a working camera over the **CPU/IO-board JTAG**,
using the host→XMD bridge built this session (see
`/home/simukka/src/RED/r1mx/firmware/reverse/build_32/host_xmd_bridge.md`,
[[host-xmd-bridge]]). It is **read-only** throughout.

**Inputs we already have:** the bridge (Channel A gdb stub `:2345`, Channel B `xmd_agent`+`xmd_rpc`),
`/home/simukka/src/RED/r1mx/firmware/scripts/rsp.py` /
`/home/simukka/src/RED/r1mx/firmware/scripts/lockstep_diff.py`, the Build-32 image+decompile, the
memory map (`/home/simukka/src/RED/r1mx/firmware/reverse/build_32/re_reference.md`), and the QEMU
fork (`/home/simukka/src/qemu-r1mx/hw/ppc/r1mx_virtex4.c`: XIntc + `xlnx.opb-pci-host`
+ DMA already present; IRQ lines 0–2 used, 3–31 free).

---

## Command conventions — which tool each block goes into

Commands here are split by **where you run them**. Copy each fenced block into the tool named
on the line just above it:

- **Host (Bash)** — a Linux shell on the host, run from the repo root
  `/home/simukka/src/RED/r1mx`. Paths are the Linux absolute paths used everywhere else in
  this doc. Fenced as ```` ```bash ````.
- **XMD console (in VM)** — the interactive `xmd%` Tcl prompt inside the WinXP VM `r1mx_32`
  (the only machine with the JTAG cable passed through). Fenced as ```` ```tcl ````.
  **File paths in XMD use the shared-folder drive `Y:\r1mx\` (forward-slash form
  `Y:/r1mx/...`), which maps to the repo root — NOT the Linux `/home/...` path.** Host and VM
  see the same bytes; only the path spelling differs.

A `# …` line in a Bash block and a `;# …` tail in an XMD block are comments — safe to omit.

---

## ⚠️ Safety — a working camera is production hardware (stricter than the sandbox)

Everything in `/home/simukka/src/RED/r1mx/firmware/reverse/build_32/debug_interfaces.md §7` applies, plus:
- **Measure Vref before connecting.** Confirm the chain (XC2C256 `16d4a093` + XC4VFX100
  `01ee4093`, PPC405 PVR `0x20011470`).
- **READ-ONLY, hardware breakpoints only.** `/home/simukka/src/RED/r1mx/firmware/scripts/rsp.py` stays `allow_write=False`; `set_bp` is
  HW (`Z1`/IAC, no memory patching). NEVER: iMPACT Program/Erase/Blank/SVF/eFUSE; XMD
  `rst`/`mwr`/`rwr`/`dow`; RSP `Z0`/`M`/`P`. `xmd_agent` denylist must stay active.
- **No reset on a working camera.** `rst` was acceptable only on the sandbox; here it is
  forbidden. To re-run boot: physical power-cycle by the operator, never `rst`.
- **Watchdog note:** while XMD is attached, debug mode masks the watchdog — the camera will
  NOT power-cycle (running or halted), giving unlimited inspection time. Halting is safe.
- Keep sessions short and **log every command + output** (the bridge already round-trips
  through files; archive `/home/simukka/src/RED/r1mx/firmware/scratch/xmd_bridge/` transcripts).

---

## Phase 0 — Bridge up & re-derive the relocation offset (DO NOT assume the bench values)

The running image is a **relocatable load**: on the bench unit `.text` was `+0x10040` and
`.data/.bss` `+0x200` off the file. **A different camera/build may relocate differently — always
re-derive both deltas first**, or every address will be wrong.

1. **Bring up Channel A (gdb stub).** Add the host port-forward, then start the stub in the VM.

   Host (Bash):
   ```bash
   VBoxManage controlvm r1mx_32 natpf1 "xmdgdb,tcp,127.0.0.1,2345,,1234"
   # undo later:  VBoxManage controlvm r1mx_32 natpf1 delete xmdgdb
   ```

   XMD console (in VM):
   ```tcl
   connect ppc hw            ;# starts the GDB stub on guest TCP 1234
   ```

   Verify from the host (Bash) — expect a live PC/regs dump:
   ```bash
   python3 /home/simukka/src/RED/r1mx/firmware/scripts/gdb_halt_inspect.py --port 2345 --samples 1
   ```

2. **Bring up Channel B (file-queue agent)** so the host can issue `mrd`/SPR reads. In the same
   XMD console (note the `Y:` shared-folder path — the agent blocks the prompt; Channel A keeps
   serving over TCP):

   XMD console (in VM):
   ```tcl
   source {Y:/r1mx/firmware/scripts/xmd_agent.tcl}
   agent_loop                ;# blocks, polling the shared folder for commands
   ```

3. Halt at a recurring point, read a known `.text` chunk live (XMD `mrd`, driven from the host
   via Channel B), find those bytes in
   `/home/simukka/src/RED/r1mx/firmware/reverse/build_32/extracted/software.bin`, compute
   `D_text = liveVA − fileoff`. Repeat at a 2nd distant point to confirm it's uniform.
4. Read a data pointer the code builds (e.g. a `lis`/`addi` pair) live vs image to get
   `D_data`.
5. **New tool `/home/simukka/src/RED/r1mx/firmware/scripts/reloc_detect.py`** — automates 3–4
   and emits `D_text`/`D_data`; feed both into the other tools so image↔live translation is
   automatic. Host (Bash):
   ```bash
   python3 /home/simukka/src/RED/r1mx/firmware/scripts/reloc_detect.py --port 2345
   ```

**Gate:** don't proceed until `D_text`/`D_data` are confirmed.

---

## Phase 1 — Confirm build & baseline

1. **Build/version:** with the camera booted (pages mapped), read the `SUNDANCEMAGIC_^*%#_
   SW_RELEASENAME=` / `SW_VERSION=` block (image `0x64cb08…`, live = `+D_data`-ish; or scan).
   Record the exact build (expect 32.0.3; note any difference — it changes the decompile map).
2. **Memory map sanity:** confirm peripheral bases respond
   (`/home/simukka/src/RED/r1mx/firmware/reverse/build_32/re_reference.md` table).
3. **Interrupt baseline:** dump XIntc `ISR/IPR/IER/IVR/MER` (`0xe0800000+0/4/8/18/1c`) on the
   booted camera — this reveals **which IRQ lines are live** (the device→line map QEMU needs).

---

## Phase 2 — Enumerate live tasks → map each to its driver/device

On a working camera the task set is populated and running; this is the principled way to learn
which device each driver waits on.

1. **New tool `/home/simukka/src/RED/r1mx/firmware/scripts/task_walker.py`** (Channel B): walk the VxWorks active task
   list, and for each TCB print name, state, priority, saved PC/SP, and pend object. Needs the
   VxWorks 6.4 TCB layout — derive offsets from the decompile (`FUN_005aaf5c` references the
   kernel ctx `0xe9c3e0`, readyQ `0x010d0584`; cross-ref VxWorks 6.4 `taskLib`/`windLib`).
2. Translate each task's saved PC by `−D_text` → image VA → MCP `lookup_function` → driver name.
3. Build the table: **task → driver → device → semaphore/MQ → XIntc line**. This is the
   spec sheet for the QEMU device models.

---

## Phase 3 — Per-device live capture (the data QEMU needs)

For each device QEMU still needs — **`audio_pci`, `sensor`**, and to *validate* DMA / XPci /
histogram / PIT — capture four things by breakpointing the driver (HW bp at `driver_VA + D_text`):

A. **Init register sequence** — HW bp at driver init; single-step and log every MMIO
   read/write (addr, value, R/W). New tool **`/home/simukka/src/RED/r1mx/firmware/scripts/mmio_trace.py`**: single-step,
   decode each load/store (instruction from image at `pc−D_text`), resolve the effective
   address, and record accesses to peripheral ranges. → the register script the model must honor.
B. **Ready handshake** — capture what the driver polls and the value that lets it proceed
   (`/home/simukka/src/RED/r1mx/firmware/scripts/lockstep_diff.py --mmio-capture` at the poll
   site) → the model's "ready" semantics.
C. **ISR behavior** — HW bp at the device's ISR (from Phase 2's IRQ map): which status reg it
   reads, what it writes to ack, what it `semGive`s. → the model's interrupt semantics.
D. **PCI config space (audio_pci)** — read its config space through `xlnx.opb-pci-host`
   (vendor/device ID, class, BARs) so the PCI device model matches. New helper
   **`pci_config_read`** (drive the XPci bridge config-access registers via `mrd`/Channel B).

---

## Phase 3E — Physical controls (buttons, multi-axis switch, LEDs, soft power)

QEMU can't guess human-input behavior — only a live press reveals it. **This phase needs the
operator to physically press each control**, so the tool prompts and waits for an Enter
confirmation per control.

**Wiring reality (decides the method).** `re_reference.md` notes there is **no `xgpio.c`** —
GPIO expansion uses **PCA9698 I²C I/O-expanders driven by the XIic driver (`0xb2600000`)**.
So a button is **not** a register you can poll: its state arrives over I²C and the firmware
caches the *decoded* state in DDR. The REC/OK LEDs are PCA9698 **outputs**.

**Method = DDR-diff (read-only).** Snapshot a candidate DDR window → operator presses & holds →
snapshot again → diff; the changed bit is the software-visible button state; release reverts it
(the confirmation a real button was found). **Do NOT read XIic data/status registers to "see" the
button** — reading an I²C RX-FIFO or status register has SIDE EFFECTS (pops the FIFO / clears
flags) and would corrupt the live driver. DDR reads have no side effects. (To later pin the exact
PCA9698 chip/port/bit a software bit comes from, single-step the I²C read in the driver and read
the *destination GPR* — side-effect-free — rather than re-reading the FIFO.)

**Controls to capture** (operator inventory):
- **SD-card board (left side):** Record, Button 1, Button 2 (1 & 2 user-programmable).
- **UI board (back):** A, B, C (programmable?), Sensor, Exit, Video, **Select** (multi-axis nav
  switch — capture Up/Down/Left/Right + center press separately), Undo, System, Record,
  Previous, Backwards, Play, Forwards, Next. *(Note: there are TWO Record buttons — disambiguated
  `record_left` vs `record_ui`.)*
- **LEDs next to the LCD:** REC, OK — captured as outputs (diff between LED-off and LED-on states
  the operator drives).

**⚠ Soft power button.** The power button is a **soft** button: a press hands a shutdown/standby
event to the firmware, which **may power the camera off and end the JTAG session**. So it is
**opt-in (`--include-power`), TAP-only (never hold), captured last**, and the tool detects the
link dropping after the tap. Worth capturing separately: the shutdown *handler* address (break
where the power event is dispatched) for QEMU's power model.

**Tool: `/home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py`** (interactive, read-only,
reuses `camera_probe.Camera`). Run with the camera **fully booted and running** (the firmware must
be actively polling the expanders). Host (Bash):
```bash
python3 /home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py \
    --id <camera-name> \
    --boards "cpu=…,ui=…,sd=…" \
    --watch 0x010d0000:0x400 --watch 0x01100000:0x400 \
    --controls record_left,b1,b2,ui_a,ui_b,ui_c,select_press \
    --leds rec,ok
# list every control name:
python3 /home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py --list
# soft power (tap-only, risky — do last):
python3 /home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py --id <cam> \
    --watch 0x010d0000:0x400 --controls power --include-power
```
`--watch ADDR:LEN` are candidate DDR windows where the firmware caches input/LED state. Output:
per-camera `buttons_*.{json,md}` under `camera_reports/<id>/` listing each control → `addr:bit`,
polarity, revert-confirmed — the spec for the QEMU PCA9698 expander model and button injection.

**Sub-step 3E.0 — auto-locate the button-state DDR global (do this first).** You won't know which
DDR address mirrors button state up front. `--auto-locate` finds it: it has the operator **hold one
reference button across several press/release rounds** while it sweeps a bounded `--region` each
round, and keeps only the bytes that **toggle consistently** — changed on every hold, with a single
stable pressed value and a single stable released value (disjoint). That stability test is what
rejects the constant DDR churn from counters/timers/stacks; more `--rounds` = cleaner result. It
prints ready-to-use `--watch` window(s). Seed `--region` from `D_data` (run `camera_probe.py` first)
or the I²C/PCA9698 driver's state area; keep it bounded (it re-reads the region each round over
Channel B). Host (Bash):
```bash
python3 /home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py \
    --id <camera-name> --auto-locate \
    --region 0x010d0000:0x4000 --ref-control record_left --rounds 4
# -> prints e.g.:  --watch 0x010d0038:0x14
# then run the full capture (Phase 3E) with the located window(s).
```

**→ QEMU:** add the PCA9698 expander(s) as I²C devices **on the existing XIic bus
(`0xb2600000`)** in `r1mx_virtex4.c`, map each captured `addr:bit` back to its expander
chip-address/port/bit, and inject presses via `qom-set` / the monitor; surface LED outputs so a
UI/log shows REC/OK.

---

## Phase 4 — Healthy-boot trace (the progression the bench unit never reaches)

Set a breakpoint ladder through the boot and capture the order devices come up:
`usrInit (0x36c350 + D_text)` → kernelInit → usrRoot/taskSpawn → app (Sundance) init → each
driver init → first frame/idle-with-work. Record, at each rung, the task that runs and the
device it touches. This gives the **dependency order** QEMU must reproduce (and confirms our
Phase-5 PIT/timer model fires in the right place).

---

## Phase 5 — Scaffold & validate the QEMU models

In the fork (`/home/simukka/src/qemu-r1mx`, branch `r1mx`):
1. Add `audio_pci` as a **PCI device behind `xlnx.opb-pci-host`** (IDs/BARs from Phase 3D),
   and `sensor` as its MMIO/FPGA device — each on the **XIntc line from Phase 1/2**. Add the
   **PCA9698 button/LED expander(s) on the XIic bus** (chip/port/bit from Phase 3E).
2. Implement registers per the **Phase 3A/3B captures**; raise IRQ per **3C**.
3. **Validate with `/home/simukka/src/RED/r1mx/firmware/scripts/lockstep_diff.py`**: boot QEMU + (if available) the working camera, step
   both through the driver init, and diff — first divergence = a model gap; fix; repeat. Use
   `--mmio-capture` to pull ground-truth values.
4. Success = QEMU boots past the idle point the bench unit is stuck at (tasks get readied,
   `readyQHead != 0`) and reaches the same milestone as the working camera.

---

## Tools (all read-only)

**`/home/simukka/src/RED/r1mx/firmware/scripts/camera_probe.py`** is the re-runnable orchestrator
(Channel B). It already implements: build confirm + `D_text` derivation (Phase 0, by fingerprinting
live `.text` vs the image — build-agnostic, no hardcoded addresses), best-effort `D_data` (Phase 0),
XIntc interrupt baseline (Phase 1), peripheral memory-map probe (Phase 1), and per-driver
`mmio_trace` (Phase 3A). Output: per-camera JSON+Markdown under
`/home/simukka/src/RED/r1mx/firmware/reverse/build_32/camera_reports/<id>/`, tagged
with `--id` and operator-supplied `--boards "cpu=…,audio=…,sensor=…"`. Fails fast if XMD has no
live debug link (recover with the XMD `connect ppc hw` command in the VM).

Run it once the bridge is up (Phase 0). Host (Bash):
```bash
python3 /home/simukka/src/RED/r1mx/firmware/scripts/camera_probe.py \
    --id <camera-name> \
    --boards "cpu=…,audio=…,sensor=…" \
    --phases reloc,irq,memmap
```

Still to add (as further `/home/simukka/src/RED/r1mx/firmware/scripts/camera_probe.py` phases):

| Tool/phase | Purpose |
|------|---------|
| `task_walker` (Phase 2) | enumerate VxWorks tasks → driver/device/sem/IRQ map (needs TCB offsets) |
| `pci_config_read` (Phase 3D) | read audio_pci PCI config space via the XPci bridge |
| ready-handshake / ISR capture (Phase 3B/C) | reuse `/home/simukka/src/RED/r1mx/firmware/scripts/lockstep_diff.py --mmio-capture` at poll/ISR sites |

**`/home/simukka/src/RED/r1mx/firmware/scripts/button_capture.py`** (Phase 3E) is the interactive,
read-only physical-control capture: it prompts the operator to press/hold/release each button (and
drive the REC/OK LEDs) and diffs DDR to find the software-visible `addr:bit` for each — see Phase 3E
for the full inventory, the PCA9698-over-I²C method, and the soft-power caveat.

**Operational note:** the XMD↔PPC405 debug link is NOT permanent — it can drop (camera
power-cycle or JTAG desync), after which XMD returns "Debug Operation Not Supported". Recover
by re-running the XMD command `connect ppc hw` in the VM console;
`/home/simukka/src/RED/r1mx/firmware/scripts/camera_probe.py` detects this and aborts with
guidance rather than emitting an empty report.

## Deliverables
- Confirmed build + `D_text`/`D_data` for the working camera.
- `task → driver → device → IRQ line` table.
- Per-device register/handshake/ISR captures + audio_pci PCI config.
- **Physical-control map: each button/switch → `addr:bit` (and PCA9698 chip/port/bit) + REC/OK
  LED outputs**, for the QEMU expander model + button injection.
- Boot dependency-order trace.
- Scaffolded `audio_pci` + `sensor` QEMU models (+ PCA9698 button/LED expander), validated by
  lock-step vs the camera.

## Risks / notes
- Production hardware: strictest read-only discipline; operator does any power-cycle.
- MMU/TLB: memory reads are virtual + TLB-coverage dependent — capture at contexts where the
  target pages are mapped (or via the running driver's own context).
- Relocation may differ from the bench unit — Phase 0 is a hard gate.
- If the working camera's build ≠ 32.0.3, re-baseline the decompile before trusting addresses.
- Cross-reference VxWorks 6.4 `taskLib`/`windLib`/`semLib` structures (BSP sources in
  `/home/simukka/src/RED/Xilinx_ISE_DS_Lin_14.7_1015_1/`) for exact TCB/queue offsets.