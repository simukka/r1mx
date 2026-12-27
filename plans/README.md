<!-- TIER: CANON — see /TRUTH_TIERS.md -->
# plans/ — working plans & hypotheses

In-progress plans, investigations, and proposals. **Most content here is T2 (hypothesis):
reasoned but not yet verified against the arbiter (QEMU / live JTAG).** Verify before acting
on hardware. See `/TRUTH_TIERS.md`.

When a plan's conclusions are proven, migrate the verified facts into the relevant CANON index
(`qemu_xilinx_drivers.md`, or `firmware/reverse/build_32/re_reference.md`) and leave the plan
as history.

| File | Tier | Topic |
|------|------|-------|
| `qemu_xilinx_drivers.md` | CANON | **Emulator master index** — peripheral models, Phases 1–5 |
| `qemu_nor_pflash_interleave.md` | T2 | QEMU NOR flash / pflash interleave modelling |
| `qemu_gui_status_lcd.md` | T2 | Status-LCD activity in the `--gui` emulator |
| `working_camera_jtag_analysis.md` | T2 | SOP: capture live behaviour from a working camera over JTAG |
| `ata_live_hw_read.md` | T2 | Reading ATA/storage state on live hardware |
| `flash_rom_preservation_backup.md` | T2 | Preservation backup of internal-flash calibration/identity |
| `io_fpga_bitstream_decompile.md` | T2 | Decompiling the IO-FPGA bitstream toward readable HDL |
| `scaleform_gfx_sdk_crossref.md` | T2 | Cross-reference Build 32 vs Scaleform GFx SDKs |
| `swf_gui_replacement.md` | T2 | Replacing the SWF GUI in firmware |
| `rust_sdk_xmlsocket.md` | T2 | Rust SDK wrapping the camera XML-socket protocol |
| `toolkit_connectivity_mcp.md` | T2 | Connectivity model + MCP for the toolkit |
| `unify_build32_source_tree.md` | T2 | Unify the Build 32 reconstruction into one buildable tree |

*Files were renamed 2026-12-27 from conversation-slug names to topic names.*
