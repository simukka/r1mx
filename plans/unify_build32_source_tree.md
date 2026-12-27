<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Unify the Build 32 reconstruction into one buildable source tree

## Context

`firmware/reverse/build_32/src/` has accreted **five parallel reconstruction approaches** at
different maturity levels, and a now-obsolete binary-patch build:

- **Canonical:** `units/*.c|.cpp` (~30 functions, 19 byte-exact) driven by the mature
  `lift → funcmatch → recon_status → relink` pipeline. This is the system we keep.
- **Raw intake:** `all_functions/` (10,554 Ghidra pseudocode files) — read by `lift.py`.
- **Exploratory/orphan:** `xmlsocket/` (590 files), `usrRoot/`, `boot.c`/`uart.c`/`ssd.c`
  (+ `.o`), `r1mx_firmware.ld` — superseded experiments, not in any build.
- **Obsolete crutch:** `patches/patches.S` (+ Makefile targets `r1mx/all/bare/full/verify/
  install`, the `--patched` flag, `extracted/software.patched.r1mx.bin`). These were
  symptom-fixes for the wrong load base `0x0`. As recorded in
  `boot_reconstruction_status.md` (2026-06-21), the **original `software.bin` now boots fully
  at base `0x10000`** and the patched image regresses — so the patches are dead.

There is also **no language-server config**, so the reconstructed C/C++ can't be navigated or
type-checked in VS Code.

**Goal:** one clean, VS Code-navigable source tree that (1) builds a **bit-for-bit copy of the
original Build 32** via the existing carve-out relink model, (2) drops the patch crutch
entirely, and (3) keeps the incremental reconstruction pipeline working — now organized to
mirror the firmware's real source layout so each lifted function has a natural home.

User decisions: mirror the original module tree; archive exploratory trees to `attic/` (keep
the Ghidra intake); **remove the patch system entirely** (rely on git history); full clangd +
shared headers.

## Target layout

```
firmware/reverse/build_32/
  src/
    red/                         # provenance==red, mirrors firmware __FILE__ paths
      app_modules/
        ui_engine/flashvx.cpp        (from units/flashvx.cpp)
        common/utils_thunks.c        (from units/common_utils_thunks.c)
        common/diag_thunks.c         (from units/common_diag_thunks.c)
        digmag/red_app_proof.c       (from units/red_app_proof.c)
        ui_ip/xmlsocket_conn_ops.c   (from units/xmlsocket_conn_ops.c)
        flashutils/upgrade_verify.c  (from units/upgrade_verify.c)
      lib/libsensor/sensor_slot_ioctl.c
    hw/mmio_leaves.c                  # provenance-unknown MMIO leaves
    include/                          # shared decls for clangd/IntelliSense
      vx_types.h  red_types.h  symbols.h
    ghidra/                           # renamed from all_functions/ (lift.py intake)
    data_symbols.ld  functional.txt   # moved up from units/
    manifest.json  manifest.csv  recon_status.json
    Makefile  README.md  .clangd  compile_commands.json(gen, gitignored)
    build/                            # artifacts (gitignored)
  attic/                              # archived, not built
    xmlsocket/ usrRoot/ boot.c boot_entry.S uart.c ssd.c r1mx_firmware.ld
    libc_leaves.c (illustrative vendor near-match, not a real target)
    README.md (one line: why this is here)
```

`units/` disappears; its files move into `red/`, `hw/`, or `attic/`.

## Work

### 1. Reorganize sources (git mv)
- Move each `units/*.c|.cpp` to its module path above; move `data_symbols.ld` and
  `functional.txt` to `src/`. Update each unit's header `Module:` line to match its new path.
- `git mv all_functions/ src/ghidra/`.
- `git mv` the exploratory orphans + the stray `.o` files to `attic/`; add `attic/README.md`.

### 2. Retarget the pipeline scripts (the only code change with real risk)
The scripts hard-code `src/units`. Point them at the new roots and recurse:
- `firmware/scripts/funcmatch.py` — `UNITS`/`DATA_LD` constants → source root is `src/`,
  `DATA_LD = src/data_symbols.ld`. Unit discovery via `rglob("*.c"|"*.S")` under `src/red`
  + `src/hw`, excluding `include/`, `ghidra/`, `build/`.
- `firmware/scripts/relink.py` and `recon_status.py` — use the same recursive discovery
  (they import `funcmatch` primitives, so centralize the glob in `funcmatch`).
- `firmware/scripts/lift.py` — `--scaffold` writes the new unit into `src/red/<module>/…`
  derived from the manifest `module` field (fallback `src/red/_unsorted/`).
- `gen_symbols_ld.py` / `build_provenance_map.py` — confirm they only read `manifest.json`
  and `software.bin` (no `units/` path); adjust if any reference moved files.

### 3. Remove the patch system
- Delete `src/patches/` and `extracted/software.patched.r1mx.bin` (+ `build/` patch artifacts).
- Rewrite `src/Makefile`: drop `r1mx/all/bare/full/verify/install`, `EXPECT_SHA`,
  `REDUNDANT`/`MOVED_TO_QEMU`, and the patch-assembly vars/recipe. Keep `manifest`, `relink`,
  `verify-relink`, `verify-units` (update paths to the new tree, list all byte-exact units),
  `recon-status`, `clean`, `help`. Add the two targets in §4.
- `firmware/scripts/qemu_boot.sh` — remove `--patched`, `USE_PATCHED`, `PATCHED_NAME`, and the
  patched branches; always load `software.bin` at `0x10000`. Drop the build13 `.patched`
  variant too.
- Repoint the ~5 scripts that **default** to the patched binary back to `software.bin`:
  `trace_dispatch_path.py`, `trace_root_task.py`, `bp_verify.py`, `smoke_test.py`,
  `test_re_facts.py` (this one asserts the patched SHA — replace with the identity check in §4).
  Scrub `--patched` from docstrings in the remaining scripts.
- Docs: rewrite `src/README.md` (carve-out build only); update the QEMU section of
  `CLAUDE.md` (firmware is the **original** `software.bin`; the source build is `make relink`);
  prune the patch tables / `--patched` examples from `re_reference.md` and `qemu_howto.md`.

### 4. Make "bit-for-bit identical to original" a first-class gate
The relink model already overlays byte-exact units onto the original substrate. Add a strict
identity build so the north-star is checkable:
- `firmware/scripts/relink.py` — add `--identity` (overlay **only** byte-exact units, skip
  `functional` intentional-diff units) and assert
  `sha256(software.relinked.bin) == sha256(../extracted/software.bin)`.
- `src/Makefile` — `make verify` ⇒ `relink.py --identity` (the bit-for-bit gate);
  keep `make relink` as the working reconstructed image (byte-exact + functional overlays).
  As more functions reach byte-exact, the overlaid fraction grows while identity still holds.

### 5. Language-server setup (clangd + shared headers)
- `firmware/scripts/gen_compile_commands.py` (new, host) — walk `src/red`+`src/hw`, emit
  `src/compile_commands.json` with the pinned flags from `toolchain/toolchain.mk`
  (`WR_CFLAGS` for `.c`, `WR_CXXFLAGS` for `.cpp`) + `-I src/include`. Wire `make compile-commands`.
- `src/.clangd` — `CompileFlags: { Remove: [-mcpu=*, -ffreestanding], Add: [--target=powerpc-unknown-eabi, -nostdlibinc] }`
  so clang's PPC frontend accepts the GCC-3.4.4 flags.
- `src/include/` — `vx_types.h` (STATUS/BOOL/UINT8-32, etc.), `red_types.h` (`FlashRect` and
  other discovered structs), `symbols.h` (generated `extern` decls for `FUN_<addr>` and
  `D_/B_<addr>` from the manifest so cross-image references resolve). Add a thin
  `#include "red_types.h"` to units that currently declare types inline (e.g. `flashvx.cpp`).
- `.gitignore` — add `compile_commands.json` (absolute paths are machine-specific).

## Critical files
- Rewrite: `src/Makefile`, `src/README.md`, `firmware/scripts/qemu_boot.sh`.
- Edit (path roots): `firmware/scripts/funcmatch.py`, `relink.py`, `recon_status.py`, `lift.py`.
- New: `firmware/scripts/gen_compile_commands.py`, `src/.clangd`, `src/include/*.h`.
- Delete: `src/patches/`, `extracted/software.patched.r1mx.bin`.
- Moves: `src/units/*` → `src/red|hw|../attic`; `src/all_functions/` → `src/ghidra/`.
- Doc edits: `CLAUDE.md`, `re_reference.md`, `qemu_howto.md` (+ ~5 script docstrings).

## Verification
1. **Tooling still works after the move** (in the container):
   `make -C src verify-units` — every byte-exact unit still rebuilds to original bytes
   from its new path.
2. **Bit-for-bit identity** (the headline goal):
   `toolchain/in-container.sh make -C src verify` — relink with `--identity` and confirm
   `sha256(software.relinked.bin) == sha256(extracted/software.bin)`.
3. **Dashboard intact:** `make -C src recon-status` shows the same byte_exact/functional/draft
   counts as before the reorg (no regressions from the path changes).
4. **Original boots, no patches:** `firmware/scripts/qemu_boot.sh --debug` (no `--patched`
   flag exists) loads `software.bin` at `0x10000` and reaches the WIND idle scheduler /
   live tasks (per `boot_reconstruction_status.md`).
5. **Language server:** `make -C src compile-commands`, open `src/red/app_modules/ui_engine/
   flashvx.cpp` in VS Code with clangd — `FlashRect` and cross-refs resolve, no flag errors.
6. `grep -rn "\-\-patched\|software.patched\|patches.S" firmware/ plans/ CLAUDE.md` returns
   nothing live (only git history).