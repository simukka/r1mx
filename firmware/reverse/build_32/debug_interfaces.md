<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# RED ONE Build 32 — Debug Interface Analysis
**Status: Initial findings complete**

---

## Summary

Build 32 has **three distinct live debug surfaces** confirmed by static analysis:
1. **WDB over Ethernet (UDP 17185)** — always-on, no build flag disables it
2. **USB serial shell** — activatable by changing `DEBUG.USB.CONNECTION` param
3. **XUartNs550 UART** — hardware serial, TTY0 assigned to internal (lens/RS-232)

---

## 1. VxWorks WDB Agent (Wind River Debug)

### Status: **ALWAYS-ON** in release builds

**Function: `usrWdbInit` at `0x0036B3DC`**  
Called unconditionally from the main BSP init function at `0x0036B7EC`. No build-time or runtime conditional disables it.

### Transport
- **Protocol:** UDP (Ethernet)
- **Device:** `xemaclite(0,0)` — Xilinx XEmacLite (Ethernet MAC Lite FPGA core)
- **Camera IP:** `192.168.0.2`
- **Host IP:** `192.168.0.1` (default boot config)
- **UDP Port:** `17185` (0x4321) — stored to BSS at `0xE9C4BC`
- **Boot config string:** `xemaclite(0,0)host:vxWorks h=192.168.0.1 e=192.168.0.2 u=xemhost`

### Key Disassembly — `usrWdbInit` (0x36B3DC)
```
0036B3DC:  stwu  r1, -0x20(r1)       ; frame
0036B3E0:  mflr  r0
0036B3E8:  lis   r31, 0x101          ; BSS base 0x1010000
... [parse Ethernet device name from config string] ...
0036B4CC:  li    r0, 0x4321          ; WDB port = 17185
0036B4D4:  addi  r3, r3, -0x3120    ; r3 → WDB comm if struct (BSS)
0036B4DC:  li    r4, 5               ; WDB_COMM_END = 5 (Ethernet END driver)
0036B4E0:  li    r6, 5
0036B4E4:  sth   r0, -0x3b44(r9)    ; store port to 0xE9C4BC (BSS)
0036B4E8:  bl    0x5a153c            ; wdbEndPktDevInit()
0036B4FC:  cmpwi cr7, r3, -1        ; check success
0036B500:  beq   cr7, 0x36b57c      ; on fail → return -1
[success path continues to wdb task init calls]
```

### Caller — BSP Init at `0x36B7EC`
```
0036B7FC:  bl    0x36b3dc            ; usrWdbInit()
0036B800:  cmpwi cr7, r3, -1
... [set up taskSpawn args] ...
0036B824:  beq   cr7, 0x36b8c0      ; if WDB init failed, exit
0036B828:  bl    0x5a2a28            ; spawn WDB task (priority=3, stack=8K)
; followed by many more WDB init calls:
0036B830:  bl    0x59e4b8            ; wdbEvtptLibInit or similar
0036B834:  bl    0x59b140            ; ...
0036B838:  bl    0x59b558
0036B83C:  bl    0x59af48
... [10+ more WDB sub-init calls]
0036B884:  bl    0x36b5c4            ; wdbIsInitialized check / bp install
```

### Exploitation
To connect WindRiver Workbench (or `wdbrpc` client):
1. Connect Ethernet to camera (straight or cross cable; camera is 192.168.0.2)
2. Set host to 192.168.0.1/24
3. Connect WDB target: UDP 192.168.0.2:17185
4. Grants full read/write memory access, task listing, breakpoints, symbol lookup

**Security note:** The WDB protocol has no authentication. Any host on the same subnet can connect.

---

## 2. USB Serial Shell (`UiUsbSerial`)

### Class
- **Source:** `app_modules/ui_usb/uiusbserial.cpp`
- **Symbol string:** `_ZTV11UiUsbSerial` at `0xDCB3BC` (VTable)
- **Symbol strings:** `_ZN11UiUsbSerial14runTargetShellEv`, `_ZN11UiUsbSerial21ProcessUsbDebugChangeER8ParamRef`

### Methods (C++ mangled names → addresses TBD)
| Method | Demangled | Purpose |
|--------|-----------|---------|
| `_ZN11UiUsbSerial14runTargetShellEv` | `runTargetShell()` | Spawns VxWorks shell over USB |
| `_ZN11UiUsbSerial21ProcessUsbDebugChangeER8ParamRef` | `ProcessUsbDebugChange(ParamRef&)` | Callback triggered by param change |
| `_ZN11UiUsbSerial18IsConnectionActiveEv` | `IsConnectionActive()` | Check USB CDC-ACM link state |
| `_ZN11UiUsbSerial12WriteMessageERKSsb` | `WriteMessage(const string&, bool)` | Write to USB serial |
| `_ZN11UiUsbSerial11ReadMessageEPv` | `ReadMessage(void*)` | Read from USB serial |

### Trigger Parameter
```xml
<Param name = "DEBUG.USB.CONNECTION" type = "integer" value = "0"/>
```
- **Default value:** 0 (shell disabled)
- **Changing to non-zero value** triggers `ProcessUsbDebugChange()` → calls `runTargetShell()`
- Changeable via WDB, or via camera's parameter set API over Ethernet

### Hardware: NET2280 USB-to-PCI Bridge
- `usbNET2280Debug` symbol present
- PLX/NetChip NET2280 chip bridges USB device port to PCI bus in FPGA
- Camera appears as USB device (not host) to connected PC
- Likely enumerates as CDC-ACM (virtual COM port) when debug enabled

### How to Enable
Option 1 (via WDB):
```
wdbMemWrite(DEBUG_USB_CONNECTION_ADDR, 1, 4)  ; write 1 to DEBUG.USB.CONNECTION
```
Option 2 (via Ethernet REST/param API if exposed).

**Once enabled:** Connect USB cable, find `/dev/ttyUSB0` (Linux) or COM port (Windows), open at configured baud rate → get VxWorks shell prompt.

---

## 3. UART Hardware (Xilinx FPGA UARTs)

### Two UART Drivers Present

#### XUartLite (Xilinx UART Lite)
- Simple, fixed baud rate (baked into FPGA bitstream)
- Functions: `XUartLite_CfgInitialize`, `XUartLite_Send`, `XUartLite_Recv`, etc.
- Source: `xuartlite.c`, `xuartlite_sio_adapter.c` (BSP driver)
- **Config table:** `XUartLite_ConfigTable` (symbol string at `0xDF7930`) — actual MMIO address in ConfigTable (TBD)

#### XUartNs550 (16550-Compatible UART)
- Programmable baud, data format, FIFO
- Functions: `XUartNs550_SetBaud`, `XUartNs550_SetDataFormat`, `XUartNs550_SetFifoThreshold`, etc.
- Source: `xuartns550.c`, `xuartns550_adapter.c` (BSP driver)
- **Config table:** `XUartNs550_ConfigTable` (symbol string at `0xDF7B3C`)
- More likely to be the external UART (RS-232 or LVTTL serial connector)

### TTY0 Assignment
- Parameter: `SYSTEM.DEV.TTY0.ASSIGNMENT` (default value: `"INTERNAL"`)
- When `"INTERNAL"`: used for internal (lens control?) serial
- Likely accepts `"EXTERNAL"` or `"CONSOLE"` to expose as debug terminal
- The `ttyswitch` driver manages redirecting TTY0 between modes:
  - `ttyswitchInit` / `ttyswitchPresent` / `ttyswitchSetChannel`

### Physical Location
RED ONE camera has a 26-pin "CONTROL" connector that includes RS-232 signals (TX/RX). The XUartNs550 likely maps to this connector. A USB-to-RS232 or direct RS-232 adapter to the CONTROL connector could give serial console access if TTY0 can be redirected.

### Serial Port Pinout — 10-pin LEMO (J5) is **RS-232**, not Ethernet

> ✅ **RESOLVED 2026-08-16 by direct copper tracing of the bench unit.**
> This connector is an **RS-232 port**. It is not Ethernet, and it never was.

**Evidence chain:** LEMO ENG 1B (10-pin) → internal cable **P/N 140-000019** →
header **J5** (`r1mx.db` `components` id 200 — the board's only `verified=1`
hardware record, which already said *"Only 6 pins are connected"*) → **U3**, a
**MAX3221** RS-232 line driver/receiver
(`components/cpu_io_board/datasheets/max3221.pdf`, TI SLLS348P; the DB has U3's
marking OCR'd as `MA32210`).

> ⚠️ **TI pin numbering, not Maxim's — the two differ and swapping them silently
> corrupts the result.** On TI's MAX3221, `RIN` is pin 8 and `DOUT` is pin 13; on
> Maxim's, those same numbers land on a charge-pump capacitor terminal and
> `FORCEON`. The table below uses TI numbering, matching the datasheet in this
> repo.

| LEMO pin | U3 pin | U3 signal | Meaning | Adapter end |
|---|---|---|---|---|
| **1** | **8** | `RIN` | RS-232 receiver input — **camera RX** | ← adapter **TXD** (DE-9 pin 3) |
| 2 | ? | — | wired, destination not yet traced | — |
| 3 | — | — | not connected | — |
| 4 | ? | — | wired, destination not yet traced | — |
| 5 | — | — | not connected | — |
| 6 | ? | — | wired, destination not yet traced | — |
| **7** | **13** | `DOUT` | RS-232 driver output — **camera TX** | → adapter **RXD** (DE-9 pin 2) |
| **8** | **14** + **12** | `GND` + `FORCEON` | signal ground | — adapter **GND** (DE-9 pin 5) |
| 9 | — | — | not connected | — |
| 10 | — | — | not connected | — |

Six wired conductors — 1, 2, 4, 6, 7, 8 — reached independently of the DB note
and agreeing with it exactly.

#### Why this closes the Ethernet question

A MAX3221 has exactly **two** RS-232-level pins, `RIN` and `DOUT`, and the trace
accounts for both. There is no transformer, no magnetics, and no third bus pin
available, so this connector **cannot carry a differential pair**. The
9-pin/4-pair RJ45 table that used to occupy this section (added in commit
`3a5d440`, no cited source) describes something that is not on this connector,
and is retained only in git history.

**Consequence for access:** physical Ethernet — and with it the unauthenticated
**WDB agent on UDP 17185** and the GPDB/`GET_FILE` service — is **not reachable
through J5**. Laird did sell an **RD1-ENET** LEMO **9-pin**→RJ45 cable for the
RED ONE, which remains evidence that a 9-pin Ethernet port exists somewhere on
the body; it is a *different* connector from this one. Inventory every LEMO on
the camera before concluding the camera has no Ethernet at all.

**Consequence for the serial path:** §Physical Location above guessed the RS-232
UART sat on a 26-pin CONTROL connector. There *is* an RS-232 UART, but its
transceiver lands here, on the 10-pin LEMO. Whether this is the **console**
(`XUartLite` @ `0xe0600000`) or one of the `XUartNs550` channels (`0xe0640000` /
`0xe0650000`, i.e. the `TTY0` lens-control path) is not yet known — see open
items.

#### Building the cable

Three wires, to a DE-9 or USB-serial adapter:

```
LEMO 1  <-  adapter TXD  (DE-9 pin 3)     camera RX,  U3 RIN
LEMO 7  ->  adapter RXD  (DE-9 pin 2)     camera TX,  U3 DOUT
LEMO 8  --  adapter GND  (DE-9 pin 5)
```

Three things will bite otherwise:

1. **These are true RS-232 levels (±5–12 V), not logic level.** Use a real
   transceiver adapter. A 3.3 V FTDI/UART cable will not work and may be damaged.
2. **Wire the TX line even if you only want to listen.** U3 pin 12 `FORCEON` is
   tied to the ground net, which arms the MAX3221 auto-power-down: with
   `FORCEOFF` high, the driver stays **disabled** until a valid RS-232 level
   appears on `RIN`. A listen-only cable can therefore make a perfectly healthy
   port look dead.
3. **Never put a Bus Pirate on LEMO 7 with the camera powered.** It is a driver
   output idling at −5…−12 V against a 1.2–5 V tolerant buffer.
   `lemo_pinout_probe.py` refuses to map it (`HOSTILE_PINS`); a DMM handles it
   fine.

Then, with the cable built:

```bash
python3 firmware/scripts/probe_serial.py --port /dev/ttyUSB0 --listen 30   # power-cycle during this
python3 firmware/scripts/probe_serial.py --port /dev/ttyUSB0              # active shell matrix
```

#### Open items

- **Trace LEMO 2, 4, 6.** They cannot be a second RS-232 channel: U3 is the only
  MAX3221 on `cpu_io_board` and both of its bus pins are taken. Live candidates
  are an accessory power rail, a cable-detect/ID line into the CPLD (U17,
  `XC2C256`), or a logic-level second port. The camera-off continuity matrix
  buckets them without risk:
  `python3 firmware/scripts/lemo_pinout_probe.py matrix --pins 10 --id bench-broken`
- **Trace U3 pin 16 `FORCEOFF`.** If it is driven by the CPLD/FPGA rather than
  tied high, the port is software-gated and may need enabling before it talks.
- **Trace U3 pin 10 `INVALID`.** If it returns to the CPLD/FPGA, the camera can
  detect cable presence — a possible trigger for a debug mode.
- **Trace U3 pin 11 `DIN` and pin 9 `ROUT`** back to the FPGA to determine
  *which* UART is behind this port. That decides whether the prize here is a
  VxWorks console or the lens-control `TTY0`, and is the highest-value remaining
  question on this connector.
- **Re-confirm on `cam-working-01`** before trusting the pinout on a working
  camera.

---

## 4. altshell (`/tffs0/altshell`)

### Mechanism
- Loaded from **TFFS flash filesystem** (`tffs0` = True Flash File System)
- Path: `/tffs0/altshell` — if this file exists on camera flash, it's loaded at boot
- String: `*** Will use alternate shell ***` suggests this replaces the standard shell
- The altshell binary is NOT present in the `roFs` embedded filesystem; it must be written to flash manually

### Access Path
- Could be written to flash via WDB memory write + TFFS file create calls
- No evidence of this being enabled in stock firmware

---

## 5. Telnetd

### Status
- VxWorks telnetd fully compiled in
- Error message: `"telnetd: A shell has not been installed - can't initialize library"`
- Requires shell to be installed first (via `shellInit()` or `usbShell`)
- **DEPENDENT** on USB shell or altshell being enabled first
- Port: standard 23 (telnet)

---

## 6. Network Configuration

### Default VxWorks Boot Config
```
xemaclite(0,0)host:vxWorks h=192.168.0.1 e=192.168.0.2 u=xemhost
```
- **Target (camera):** `192.168.0.2`
- **Host:** `192.168.0.1`
- **Device:** `xemaclite` unit 0 (XEmacLite Ethernet MAC in FPGA)
- Boot user: `xemhost`

### Ethernet MAC
- Xilinx XEmacLite — simple, interrupt-driven Ethernet MAC IP core
- Source: `xemaclite.c` (BSP), built for PPC405 at `C:/sundance/SW/32_0_3/...`
- The Ethernet port on the camera is likely the 10/100 Ethernet jack for file offload

---

## 7. JTAG / On-Chip Debug — Physical Interfaces & Safe Procedure

> Added 2026-06-05. The camera has **multiple independent JTAG chains** (one or more per
> board). Map and exercise them on the known-broken / boot-looping unit first; only then
> touch a working camera, using the read-only procedure below.

### Boards in this unit (each a candidate JTAG chain)
`audio_pci_board`, `cpu_io_board`, `power_board`, `sd_board`, `sensor_board`,
`ssd_board`, `ssd_drive`, `ui_board`, **`video_processor_board`**.
The **video_processor_board** is the prime unknown: it almost certainly carries the
second Virtex (VP-FPGA), whose package bitstream `redone.2` is RSA-signed/encrypted — a
*live* readback there would bypass the package entirely (see upgrade-rsa-signed memory).

### Confirmed chain — CPU/IO board
| Pos | Device | IDCODE | IR len | Notes |
|-----|--------|--------|--------|-------|
| 1 | XC2C256 (CoolRunner-II CPLD) | `0x16d4a093` | 8 | config/reset/power sequencing; design captured → `components/cpu_io_board/xc2c256_readback.jed` |
| 2 | XC4VFX100 (Virtex-4 FX) | `0x01ee4093` | 14 | contains PPC405 (PVR `0x20011470`); config **unencrypted** (status reg: Decryptor security=0, DONE=1, mode pins M2:M1:M0=110 slave); XMD `connect ppc hw` works with no `jtagppc_cntlr` |

DDR base `0x0`; firmware is flat-loaded so static-analysis VAs == live addresses. XMD
address-map gotcha (launch standalone, no project) + read recipe: see jtag-xmd-live-access memory.

### SAFE interfacing procedure (mandatory on a working camera)

**A. Before touching the header — voltage is the #1 physical risk.**
1. Identify the pinout (schematic or continuity): TCK, TMS, TDI, TDO, **Vref/Vtarget**, GND, (nTRST). Confirm pin 1.
2. **Measure Vref** with a multimeter. Virtex-4 / CoolRunner JTAG banks are typically 2.5 V or 3.3 V — but verify (CoolRunner-II can run 1.8 V).
3. Use a **Vref-sensing / adaptive cable** (Platform Cable USB II senses Vtarget). Confirm its Vref range covers the measured voltage. **Never** drive a fixed-voltage cable into a lower-voltage bank.

**B. Connection hygiene.**
4. Prefer **target powered OFF** when seating the connector; GND first; verify orientation; power on after the cable is seated.
5. Start at a **conservative TCK** (750 kHz–1 MHz). One cable, one chain at a time.

**C. Read-only command whitelist (safe on a live camera).**
- iMPACT: *Initialize Chain*, *Get Device ID*, *ReadIdcode*, *Get Device Signature/Usercode*, *Read Device DNA*, *read Status Register*. (CPLD `.jed` readback is read-only.)
- XMD: `connect ppc hw`, `mrd`, `rrd`, `dis`. Use `stop`/`con` only briefly; always `con` and clear breakpoints before leaving.

**D. FORBIDDEN on a working camera (can crash, corrupt, or permanently brick).**
- iMPACT: **Program, Erase, Blank Check, Verify(+program), Assign-and-Program, SVF/XSVF playback, eFUSE/BBRAM/key ops.** Erasing a CPLD or config PROM is *permanent* — we may have no reflashable image.
- Avoid **Readback-with-capture** (issues GCAPTURE; perturbs live state). Plain static config readback needs a `.msk` we don't have.
- XMD: **`rst`, `mwr`, `rwr`, `dow`/`dnld`**, long `stop` (watchdog), or leaving the CPU halted / breakpoints set.
- Do **not** `Program` even with our generated `fpga.bit` — it would reconfigure the running FPGA.

**E. Clean disconnect.** `con` (resume CPU) → `disconnect` all XMD targets → close the tool owning the cable → unplug.

### Per-header enumeration steps (run on the broken sandbox unit)
1. Locate header; measure Vref; set cable.
2. iMPACT → **Initialize Chain**; record device list, **IDCODEs**, IR lengths, order.
3. FPGAs: read **Status Register** (encryption? DONE? mode pins). CPLDs: ReadIdcode/usercode.
4. If a PPC/MicroBlaze is present: XMD `connect ppc hw` (read-only) — note PVR.
5. Record in the topology table below; save console logs.

### JTAG topology — fill in as you probe
| Board | Header (loc) | Vref | Devices (IDCODE) | PPC? | Status | Logged |
|-------|-------------|------|------------------|------|--------|--------|
| cpu_io_board | (connected) | measure | XC2C256 `16d4a093`, XC4VFX100 `01ee4093` | yes (PVR `20011470`) | FX100 unencrypted, DONE=1 | 2026-06-05 |
| video_processor_board | (VP bd header) | FX JTAG bank | XC4VFX100 `01ee4093` (2nd FX100) | not probed | configured, DONE=1, **FPGA decryptor OFF** (loaded bitstream plaintext), slave mode (M=110), usercode `ffffffff` | 2026-06-05 |
| sensor_board | — | — | none found | — | no JTAG header (bench survey) | 2026-06-05 |
| power_board | (power bd header) | ~3.3 V (XPLA3) | XCR3064XL `0484c093` (CoolRunner XPLA3, 64 MC) | no | chain valid; readback + checksum FAILED (read-protected) | 2026-06-05 |
| audio_pci_board | — | — | none found | — | **no JTAG header** (corrected 2026-06-05). Physically missing on the test unit (boot-loop cause), but not a JTAG target. | 2026-06-05 |
| ui_board | (UI bd header) | ~3.3 V (XPLA3) | XCR3032XL `0480c093` (CoolRunner XPLA3, 32 MC) | no | chain valid; **readback FAILED** (INFO:2488 — likely read-protected); checksum failed too | 2026-06-05 |
| sd_board / ssd_board | — | — | none found | — | no JTAG header (bench survey) | 2026-06-05 |

**Survey status (2026-06-05): COMPLETE.** 4 of 9 boards carry JTAG TAPs — cpu_io,
video_processor, ui, power. audio_pci / sensor / sd / ssd have **no JTAG header**. Only
unrecovered design: the VP-FPGA config (needs a live readback — **procedure:
`vp_fpga_readback.md`**). XPLA3 CPLDs (ui, power) are read-protected; CPU/IO XC2C256 was not.

---

## Debug Access Quickstart

### Step 1: WDB (immediate, no camera modification needed)
```bash
# Set your host to 192.168.0.1/24
ip addr add 192.168.0.1/24 dev eth0

# Connect WindRiver Workbench OR use wdbrpc/wtxtcl
# WDB UDP target: 192.168.0.2:17185

# Via wdbrpc (open-source WDB client):
wdbrpc 192.168.0.2 17185
```

### Step 2: USB Shell (requires WDB first)
```
# Via WDB: set DEBUG.USB.CONNECTION param to 1
# (exact BSS address of param needs to be located — TBD)
# Then connect USB and open virtual COM port
```

### Step 3: Serial console (hardware access)
- Locate RS-232 pins on CONTROL connector
- Connect at 9600 or 115200 baud (baud rate depends on XUartLite config — TBD)
- May need to change TTY0.ASSIGNMENT to "EXTERNAL" or "CONSOLE"

---

## Live USB Connection — Confirmed Findings (2026-05-09)

The camera was connected to a Linux host via USB. The following was confirmed:

### USB Enumeration
- Device: `/dev/ttyACM0` (`crw-rw---- root dialout 166,0`)
- VID:PID: `1c56:5232` (RED RED ONE)
- Speed: High Speed (480 Mbps) via xhci_hcd
- Class: CDC-ACM (bDeviceClass=2, bInterfaceSubClass=2, bInterfaceProtocol=1 AT-commands)
- Bulk IN: EP4 `0x84` — 512 B max packet
- Interrupt IN: EP5 `0x85` — 64 B max packet, 1 ms interval
- Power: Self-powered, draws 0 mA from bus

### Probe Results
The port was opened and probed at {9600, 19200, 38400, 57600, 115200} baud.
Probes sent: `\r\n`, `AT\r\n`, `ATE0\r\n`, `i\r\n`, `help\r\n`.
**No response received on any baud rate.** The USB CDC-ACM interface enumerates
unconditionally, but the VxWorks shell (`runTargetShell()`) is NOT active until
`DEBUG.USB.CONNECTION` is set to a non-zero value.

### Binary Analysis
- String `DEBUG.USB.CONNECTION` confirmed at file offset `0xD35928` (= VA, flat binary)
- Second occurrence in XML param definition at `0xC769DA`
- **No direct code pointer to `0xD35928` found in the binary** — the param is
  accessed either via the XML-driven param registry (not a direct lis/addi load)
  or via VxWorks symbol table lookup at runtime
- `_ZTV11UiUsbSerial` at `0xDCB3BC` is a **symbol name string**, not the actual vtable
- Method name strings found at `0x0064F4E8–0x0064F554`:
  `ProcessMessage`, `RunPhase`, `SocketWatch`, `runTargetShell`, `WriteMessage`,
  `ReadMessage`, `ParamRef`, `Set` — packed string constants, part of VxWorks task naming

---

## Live USB + WDB Session — Deep Probe (2026-06-03)

Re-probed the connected camera with two new, self-contained tools and a much
broader stimulus set than the 2026-05-09 pass.

### Tooling (both in `firmware/scripts/`)
- **`probe_serial.py`** (extended) — passive-listen mode, line-ending matrix
  (`\r` / `\n` / `\r\n` / Ctrl-C), DTR/RTS toggling, BREAK, modem-line readback,
  timestamped capture logs under `firmware/reverse/build_32/captures/`.
- **`wdb_probe.py`** (new) — minimal WDB ONC-RPC/UDP client (stdlib only):
  `TARGET_CONNECT` (agent/runtime/CPU/bootline/RAM-layout), `MEM_READ`, and a
  gated `MEM_WRITE`. Wire format verified against Metasploit's WDBRPC mixin;
  packet checksum self-validates as a correct one's-complement (folds to
  `0xFFFF`). Includes a `--selftest` that reads RE-map addresses from live RAM.

### USB CDC-ACM — what it can do (confirmed)
- **CDC-ACM is virtual**: baud rate is a no-op over the NET2280 USB link, so the
  old multi-baud sweep was redundant — silence at 115200 is conclusive.
- **The device acknowledges the link at the control-line level.** At open it
  reports `CTS=1`; once the host asserts **DTR**, the camera latches **`DSR=1`
  and `CD=1` (carrier detect)**. So the USB stack and `UiUsbSerial` link layer
  are alive — only the *shell data path* is gated.
- **Zero data on every stimulus**: full line-ending matrix, Ctrl-C, all four
  DTR/RTS combinations, BREAK, and an 8 s idle passive listen all returned
  **0 bytes**. Captures:
  `captures/usb_serial_20260603T182807Z.log` (active matrix),
  `captures/usb_serial_20260603T182900Z.log` (passive listen).
- **Conclusion:** consistent with `DEBUG.USB.CONNECTION = 0` — `runTargetShell()`
  has not been called, so no shell is bound to the USB data endpoints.
- **Not yet done:** a passive-listen capture across a *power-cycle* to catch any
  early-boot banner (run `probe_serial.py --listen 60` while power-cycling).

### WDB-over-Ethernet — ready, pending physical link
`wdb_probe.py` is written and framing-validated but **not yet run against the
camera**: the host is on `10.0.1.0/24` and the camera's WDB IP is `192.168.0.2`.
To execute:
```bash
# wire Ethernet camera <-> host, then (sudo, separate iface keeps your LAN intact):
sudo ip addr add 192.168.0.1/24 dev <iface>
ip neigh                       # expect an ARP entry for 192.168.0.2 once it talks
python3 firmware/scripts/wdb_probe.py            # connect + info + self-test
```
Self-test validates live RAM against the static map (e.g. `0xE9C4BC` should read
`0x00004321`, the WDB UDP port). Once `MEM_READ` is confirmed, the path to waking
the USB shell is: locate the runtime address backing `DEBUG.USB.CONNECTION`
(still the open RE problem below) and `MEM_WRITE` a non-zero value.

---

## Static Trace of `DEBUG.USB.CONNECTION` → shell (2026-06-10)

Goal: get from the param to a runtime address we can write, or a callable we can
invoke over JTAG. Result: **there is no static address backing the param**, and the
trigger chain is table-driven. Details:

### Why every xref search comes up empty
- **No code references the param string** `0xD35928` (nor the XML def `0xC769DA`),
  and **no code references the C++ method-name strings** (`runTargetShell`@`0x64F518`,
  etc.) — neither as 32-bit pointers nor as `lis`/`addi`/`ori` immediates (verified by a
  full `.text` decode tracking per-register constants). The param registry and the
  message/method dispatch are **data-table-driven** (accessed by base+index), so the
  names are pure data, not code operands.
- The decompiled corpus (`src/all_functions/`, 10 554 fns) is **incomplete** — the
  `UiUsbSerial` application methods were not auto-detected, which is the other reason
  greps miss them.

### What the symbol table does/doesn't give
- The image carries the full **VxWorks symbol table** (entry = `{flags, 0, namePtr,
  value, 0}`, stride `0x14`; name pointers are absolute file offsets == VAs). It
  resolves **C symbols** to addresses, but the C++ method names (`runTargetShell`,
  `ProcessUsbDebugChange`) are **not** value-bearing entries — only a few class symbols
  are (vtable name, and the functor thunk below).
- Resolved, confirmed addresses (C symbols, live == file offset):
  | Addr | Symbol | Role |
  |------|--------|------|
  | `0x28E9B8` | `CBMemberTranslator1<ParamRef,UiUsbSerial,…>::thunk` | the functor fired when the param changes; tail-calls the stored PMF (`ProcessUsbDebugChange`) |
  | `0x1B9E5C` | `shellBackgroundInit` | low-level shell-session spawn |
  | `0x001BB014` | (shellGenericInit core) | builds session, calls `shellBackgroundInit` |
  | `0x001BBB14` | (shellGenericInit public wrapper) | stack-builds shell config; **the shell-spawn entry `runTargetShell` ultimately calls** |
  | `0x472D3C` | `usbTcdNET2280_SundanceExec` | device-side USB target-controller driver (NET2280) |
  | `0xE1E13C` | `shellLoginInstall` | login gate (note `ClearAuthentication` method exists) |

### Trigger chain (mechanism, confirmed)
`param set "DEBUG.USB.CONNECTION"=n` → registry fires listener → `CBMemberTranslator
thunk (0x28E9B8)` → `UiUsbSerial::ProcessUsbDebugChange(ParamRef&)` → `runTargetShell()`
→ shellGenericInit (`0x1BBB14`) bound to the USB CDC-ACM tty. The VxWorks shell library
is **fully linked** (`shell*` symbols present).

### Consequence for the JTAG bootstrap
Poking a static address won't work (the param value lives in a **heap Param object**
created at runtime, and a raw write wouldn't fire the listener anyway). Two viable
live-target routes, both single sanctioned calls over XMD:
1. **Faithful:** call the param-registry set-by-name with `"DEBUG.USB.CONNECTION", 1`
   (fires the listener → shell). Needs the param-set entry fn (next TODO).
2. **Direct:** bypass the param entirely — open the USB tty and call the shell-spawn
   entry (`0x1BBB14` family) on that fd. Needs the live tty fd + correct config args.

Either way the keystone is now a *live* step (read the heap registry / call a fn), not a
further static address — the static trace is as complete as it can be.

### Direct shell-spawn route — pinned pieces (2026-06-10)
The faithful param route needs the registry set-by-name entry, which is **not cleanly
isolable statically** (the network "Set" handler `ProcessMessage_Cmnd@0x70900` is a log
formatter, not the setter; the registry is a deep C++ object graph and its set/find
methods are among the corpus's missing functions; `FUN_002AE9E8` is only the internal
path-node resolver, splits on `/`=0x2F). **Recommend the direct route instead** — it is
~90% pinned:

- **CDC-ACM tty device name = `/tyCo/cdc0`** (`@0xd2a9d8`). This is the USB Type-B serial
  port (matches the live `/dev/ttyACM0`, EP4/EP5 enum). HW UARTs are `/tyCo/0` (`@0xd28bb4`)
  and `/tyCo/1` (`@0xd465cc`); shell device prefix `/dev/shell/` (`@0x47104a`).
- **Shell-spawn chain (addresses confirmed):**
  `shellGenericInit` public `@0x1BBB14` → core `@0x1BB014` → `shellBackgroundInit @0x1B9E5C`.
  Public-entry call sites: `0x1B3D98`, `0x1B4684` (shell-lib config/login wrappers — the
  standard `shellGenericInit` path). Login gate: `shellLoginInstall @0xE1E13C`.
- NB: device names (incl. `/tyCo/cdc0`) are **not** code immediates either — they live in
  the I/O device table, referenced by data pointer. Same table-driven pattern as the params.

**Live JTAG call (direct route):** `fd = open("/tyCo/cdc0", O_RDWR, 0)` then a
`shellGenericInit`-family call (`0x1BBB14`) bound to `fd` for in/out/err. The exact arg
vector should be taken from the VxWorks 6.4 `shellGenericInit` prototype **or** by reading
an existing live shell session's config over JTAG (cheaper/safer than further static RE).

**Tooling:** `firmware/scripts/usb_shell_enable.py` (on `rsp.py`). Two phases:
`capture` (read-only) dumps the live config block `0xE1350C..0xE13544` + name buf
`0x10CF434`, verifies `/tyCo/cdc0`, and resolves `open()` from the in-RAM symtab; `arm`
(`--allow-write`, idle camera, confirm) runs `open("/tyCo/cdc0")` + `shellGenericInit
(0x1BBB14)` via a reusable `call_remote()` function-call-over-RSP harness (saves/restores
regs, HW-bp return-catcher, never patches memory). Resolve `--open-addr` from `capture`
first; `--dry-run` prints the shellGenericInit arg vector before committing.

**Arg-vector status:** `0x1BBB14` is a **config-struct session creator**, not the clean
9-arg `shellGenericInit` — its call sites (`0x1B3D98`, `0x1B4684`) feed a fat block read
from the `0xE135xx` globals + name buffer. `open()`/`iosOpen()` are **absent from the
(partial) static symtab**, so both `open()`'s address and the exact fd-slot mapping are
finalized on the live target by the `capture` phase, not fabricated here.

## Outstanding TODOs

- [ ] **Run `wdb_probe.py` against the camera** (needs Ethernet link + host IP
  `192.168.0.1/24`); confirm `MEM_READ` of `0xE9C4BC` == `0x00004321`
- [ ] **Capture a power-cycle boot banner** over USB
  (`probe_serial.py --listen 60` while rebooting the camera)
- [ ] **Find actual BSS address of `DEBUG.USB.CONNECTION` variable** (to write via WDB)
  - The param is XML-driven; BSS addr requires either WDB symbol lookup or tracing
    the XML param registration path at runtime
  - Next approach: find `shellSpawn`/`shellInit` callers → trace back to `runTargetShell`
    function address → find its caller `ProcessUsbDebugChange` → find the param read
- [ ] **Connect via WDB over Ethernet** (camera IP: `192.168.0.2`, UDP port `17185`)
  - Once connected, use `lkup "DEBUG"` and `lkup "UiUsbSerial"` to get live addresses
  - This is the fastest path to activating the USB shell
- [ ] **Extract `XUartLite_ConfigTable` and `XUartNs550_ConfigTable` MMIO bases and baud rates** from binary
- [ ] **Find `ProcessUsbDebugChange` function address** via `shellSpawn`/`shellInit` call chain
- [ ] **Verify `runTargetShell` → what VxWorks API it calls** (`shellSpawn`? `shellInit`?)
- [ ] **Confirm camera IP is 192.168.0.2 and not overridden** by a non-volatile config on flash
- [ ] **Find the CONTROL connector UART** — match XUartNs550 to physical RS-232 connector
- [ ] **Test WDB connectivity** — verify WDB task is actually running (not gated by boot flag)

---

## Key Addresses

| Address      | Description                              |
|--------------|------------------------------------------|
| `0x0036B3DC` | `usrWdbInit` — WDB agent initialization  |
| `0x0036B7EC` | BSP init function, calls usrWdbInit      |
| `0x005A153C` | `wdbEndPktDevInit` — init WDB over END   |
| `0x00E9C4BC` | BSS: WDB port variable (= 17185)         |
| `0xD5C608`   | String: VxWorks boot config w/ IP        |
| `0xDF7930`   | Symbol name: XUartLite_ConfigTable       |
| `0xDF7B3C`   | Symbol name: XUartNs550_ConfigTable      |
| `0xD35928`   | String: `DEBUG.USB.CONNECTION`           |
| `0xD30044`   | String: `/tffs0/altshell`                |
| `0xD4C50C`   | String: `/roFs/tty0app.hex`              |
| `0xDCB3BC`   | Symbol name: `_ZTV11UiUsbSerial` (vtable)|
