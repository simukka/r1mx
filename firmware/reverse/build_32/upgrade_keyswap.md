<!-- TIER: T1 — see /TRUTH_TIERS.md -->
# Installing Modified Firmware: Key Enrolment via the Live `/roFs/Red.pem`

**Status:** offline chain built and proven end-to-end (2026-08-15). Hardware phases pending.
**Goal (right-to-repair):** make a RED ONE MX accept firmware *we* sign, permanently, so these
discontinued cameras can keep being repaired and improved.

This supersedes the breakpoint-override procedure in `upgrade_bypass_procedure.md`, which was
built on **wrong addresses** — see §0.

---

## 0. Correction: the previously documented verifier addresses are wrong

The Ghidra corpus in `src/ghidra/` was generated with the image loaded at **base 0**, but
`software.bin` is a VxWorks RAM image linked for **`RAM_LOW_ADRS = 0x10000`**. The consequence
is subtle and it poisoned the whole upgrade analysis:

- **Function file names** in the corpus (`0x000a8bdc_FUN_000a8bdc.c`) are **file offsets**.
- **Data constants inside the decompiled bodies** are the literal `lis/addi` immediates, i.e.
  **runtime addresses** — 0x10000 higher.

Anyone asking "which function references the string at `0xD43000`?" therefore got the function
that references **file offset** `0xD33000`. That is exactly what happened, and it is why the
four waypoints in `upgrade_bypass_procedure.md` **never trapped on the live camera**: they are
not the upgrade pipeline at all.

Proof — the constants referenced by `FUN_000a8bdc`, read both ways:

| constant | as runtime (`file = rt − 0x10000`) | as file offset |
|---|---|---|
| `0xd42e04` | `'app_modules/profilemgr/profilemgr.cpp'` | `'led\n'` |
| `0xd42fd0` | `'ProfileMgrModule::RestoreFactoryDefaults(%s)'` | `'ot read FAULT register'` |
| `0xd43030` | `'SYSTEM.PROFILE.RESTORE.STATUS'` | `' Error\n'` |

So `FUN_000a8bdc` is **`ProfileMgrModule::RestoreFactoryDefaults`**, not the verifier.
Likewise `FUN_000af634`, `FUN_00210800` and `FUN_000adc28` are all profilemgr code. There is
also **no upgrade error flag at `0xE9E85C`** — that address is written by `FUN_0005da9c`, a
generic logger with 364 xrefs.

### Corrected address table (runtime; file offset = runtime − 0x10000)

| Role | Runtime | Ghidra file |
|---|---|---|
| `verifyFile(dataPath, sigPath)` — **THE GATE** | **`0x1B5FA8`** | `src/ghidra/0x001a5fa8_FUN_001a5fa8.c` |
| `extractAndVerify(tarPath)` — untar/decrypt/gunzip/verify ×2 | `0x1B6B1C` | `0x001a6b1c_…` |
| master decision branch in `ApplySoftwareUpgrade` | `0xE5D60` | — |
| `flashEraseRegion(name)` | `0x1B7314` | `0x001a7314_…` |
| `flashProgramRegionFromFile(name, path)` | `0x1B6E84` | `0x001a6e84_…` |
| `flashVerifyRegionAgainstFile(name, path)` | `0x1B7544` | `0x001a7544_…` |
| `setActiveImage(n)` / `getActiveImage()` | `0x1B744C` / `0x1B749C` | `0x001a744c_…` / `0x001a749c_…` |

**Return convention: `verifyFile` returns `0` on success**, non-zero on failure —
`extractAndVerify` returns 3 if the software signature fails, 4 if the FPGA one does.
(The old `r3←0` override happened to use the right value at the wrong address.)

---

## 1. How verification actually works

Verifier source module is `lib/libflashutils/extract.c` (path string at runtime `0xD52FFC`).
It is OpenSSL 0.9.8a `apps/dgst.c -verify` logic:

```
EVP_get_digestbyname("md5")                     <- MD5, not SHA-1
keypath = (*(u32*)0x00010004 == 0) ? "/roFs/Red.pem" : "/roFs/WindRiver.pem"
BIO_new_file(keypath, "r"); PEM_read_bio_PUBKEY(...)   <- parsed LAZILY, per call
BIO_read(sigbio, sigbuf, EVP_PKEY_size)         <- 128 bytes
BIO_set_md(bmd, md5); BIO_push(bmd, in)
... stream the whole plaintext through the digest BIO in 8 KB chunks ...
EVP_DigestFinal -> RSA_verify(NID_md5, md, mdlen, sig, siglen, rsa)
```

Two properties make the key-swap approach work, and both were verified, not assumed:

1. **The key is parsed lazily, inside every verify call.** There is no boot-time trust-anchor
   cache. Patching the PEM bytes in DRAM before triggering an upgrade is picked up.
2. **Exactly one key is consulted**, chosen by the word at runtime `0x10004` (= file offset
   `0x4`). That word is `0x00000000` in the shipped image — and the image's first instruction
   is `b +8`, which deliberately branches over it. So stock Build 32 always trusts
   `/roFs/Red.pem`; `/roFs/WindRiver.pem` is dead code. Across all 10,554 decompiled functions
   that selector word is read in **exactly one place**: the verifier.

### The keys

`software.bin` embeds an `RFS1` read-only filesystem at file `0x672560`, mounted as `/roFs`.
Directory entries are `<u32 rel-offset><0xB6><namelen><name>`; file content begins at
`RFS1_base + rel + 0x24`, and the node's first word is the file length.

| `/roFs` file | file offset | length | layout | verifies `redone.2/.4`? |
|---|---|---|---|---|
| `WindRiver.pem` | `0x6726F0` | 272 | LF throughout | no |
| **`Red.pem`** | **`0x9D29A8`** | **275** | **CRLF between body lines, LF on the last** | **yes** |

The two slots are formatted differently — that 3-byte difference is why a replacement must be
rendered to match its slot, not just emitted by `openssl`. `firmware/scripts/patch_pubkey.py`
derives the layout from the original blob rather than hardcoding it.

Recovered PKCS#1 v1.5 encoded message for RED's `redone.2` (textbook `md5WithRSAEncryption`):

```
0001 ffff…ff 00 3020300c06082a864886f70d020505000410 c9071e773275160a3609a7fe546c4b5a
                └ DigestInfo: OID 1.2.840.113549.2.5 (MD5) ─┘ └──── md5(software.bin) ────┘
```

---

## 2. Where the image lands — and why the brick risk is low

The flash region table is at file `0xdfbf34` (runtime `0xE0BF2C`), 7 records of `0x5C` bytes
(`+0x08 char name[0x50]`, `+0x58 size`), summing to exactly `0x8000000` = 128 MB across the
2× Spansion S29GL512N at `0xF0000000`:

| # | Region | Size | Base |
|---|---|---|---|
| 0 | `FPGA1` | 4 MB | `0xF0000000` |
| 1 | `FPGA2` | 4 MB | `0xF0400000` |
| 2 | `VxWorks1` | 16 MB | `0xF0800000` |
| 3 | `VxWorks2` | 16 MB | `0xF1800000` |
| 4 | `TFFS` | 23.875 MB | `0xF2800000` |
| 5 | `NVRAM` | 128 KB | `0xF3FE0000` |
| 6 | `CALDATA` | 64 MB | `0xF4000000` |

**These are A/B image sets, confirmed.** `ApplySoftwareUpgrade` logs
`"Current image set running appears to be %d, will update image set %ld."` and then selects
either `VxWorks1`/`FPGA1` or `VxWorks2`/`FPGA2` — **always the inactive pair**. The active set
is a single byte at **offset `0x10000` inside the `NVRAM` region**, written by
`setActiveImage(n<2)` (runtime `0x1B744C`) and read back by `getActiveImage()` masking `&1`.

Order of operations inside the upgrade:

```
erase FPGA<n> → erase VxWorks<n> → program VxWorks<n> → read-back verify VxWorks<n>
              → program FPGA<n>  → read-back verify FPGA<n>  → setActiveImage(n)
```

So the currently-running image is **never touched**, the freshly written bank is **compared
against the file before it is trusted**, and the active-set byte flips **last**. A failed or
interrupted program leaves the old bank bootable. That is a genuine failsafe, and it is the
single biggest reason this procedure is reasonable to run on the good camera.

*Open item:* nothing in this repo shows **who reads that NVRAM byte at boot** — it must be the
pre-`software.bin` stage (the bootloader that also applies the per-unit `D_text` relocation,
`0x10180` on cam-working-01 vs `0x10040` on the bench unit). Until that stage is dumped, we
cannot force a bank switch ourselves; we rely on the upgrader to do it.

---

## 3. The procedure

### Why key enrolment rather than defeating the check

We do not stop the signature check — we make it **succeed honestly**. We sign our package with
our own RSA-1024 key, and write our public key over the *live* `/roFs/Red.pem` in DRAM before
triggering the upgrade. The verifier then does a real `EVP_VerifyFinal` and passes. The image
it flashes carries our key in its own `/roFs`, so from then on we sign upgrades ourselves with
**no JTAG at all**.

This needs **no code addresses** (only the data slot, which self-verifies because the bytes
there are readable ASCII), it is **one write while idle** rather than a timing-sensitive
register override inside an active flash, and **verification stays fully on** — a corrupt
package still fails closed.

### Offline build (done — reproducible)

```bash
# 0. prove the tooling reproduces the firmware's scheme
python3 firmware/scripts/sign_upgrade.py selftest

# 1. one-time: our signing key (private key lives OUTSIDE the repo)
mkdir -p ~/.red1mx-signing && chmod 700 ~/.red1mx-signing
openssl genrsa -out ~/.red1mx-signing/red1mx_upgrade_key.pem 1024
chmod 600 ~/.red1mx-signing/red1mx_upgrade_key.pem
openssl rsa -in ~/.red1mx-signing/red1mx_upgrade_key.pem -pubout \
            -out ~/.red1mx-signing/red1mx_upgrade_pub.pem

# 2. key-swapped image (168 bytes changed, length unchanged)
python3 firmware/scripts/patch_pubkey.py patch \
    --pub ~/.red1mx-signing/red1mx_upgrade_pub.pem \
    --slot Red.pem --bump-version 32.0.4 --out software.keyswap.bin

# 3. sign both payloads with OUR key
python3 firmware/scripts/sign_upgrade.py sign --key ~/.red1mx-signing/red1mx_upgrade_key.pem \
    --data software.keyswap.bin --out redone.2.ours
python3 firmware/scripts/sign_upgrade.py sign --key ~/.red1mx-signing/red1mx_upgrade_key.pem \
    --data fpga.bin --out redone.4.ours

# 4. package
firmware/scripts/repackage_firmware.sh --input software.keyswap.bin \
    --sig2 redone.2.ours --sig4 redone.4.ours --output redone.KEYSWAP.su --verify

# 5. the exact 275 bytes for the live write
python3 firmware/scripts/patch_pubkey.py format \
    --pub ~/.red1mx-signing/red1mx_upgrade_pub.pem --slot Red.pem --out live_red_pem.bin
```

Artifacts: `firmware/builds/build_32_v32.0.4_keyswap/` (see its `MANIFEST.txt`).

**End-to-end simulation of the camera's own path passes:**

| running camera state | `redone.2` | `redone.4` |
|---|---|---|
| stock (RED's key in `/roFs/Red.pem`) | Verification Failure | Verification Failure |
| our key written into live `/roFs/Red.pem` | **Verified OK** | **Verified OK** |

The first row *is* the negative control: without the key write, the camera correctly refuses
our package and flashes nothing.

### QEMU rehearsal (done — 2026-08-15)

Both the key-swapped image and the live-write mechanics were exercised against
`qemu-system-ppc -machine r1mx-virtex4` with the image loaded at `0x10000`:

- **The key-swapped image boots** to the same app-init stage as stock (network → ATA →
  TFFS → CPLD → frame buffer → "Loading splash screen for REDONE"). A `/roFs` PEM swap
  changes nothing about boot, as expected.
- **`live_keyswap.py find` located the slot at live `0x009E29A8`** = file `0x9D29A8` +
  `0x10000`, proven by a byte-exact compare of all 275 bytes against the image on disk.
- **`live_keyswap.py write` performed the swap on a *running* target**: located the stock
  key, wrote our 275-byte PEM, read it back and byte-compared. The guest kept executing
  normally through the halt/write/resume — serial output continued into splash load.
- Independent re-check afterwards reported EXACT MATCH against the key-swapped image.

So the only thing not yet demonstrated is the camera-specific part: the live load delta on
real silicon, whether `/roFs` is readable over JTAG at idle, and the flash write itself.

### Hardware phases (pending)

1. **Bridge up, read-only.** XMD `connect ppc hw` in VM `r1mx_32`, then
   `VBoxManage controlvm r1mx_32 natpf1 "xmdgdb,tcp,127.0.0.1,2345,,1234"`. Launch XMD from a
   neutral directory (a `system.xml` in cwd restricts JTAG to seven PLB windows).
2. **Locate the live slot** — `python3 firmware/scripts/live_keyswap.py find --port 2345`.
   It scans the candidate load deltas (`0x10180` cam-working-01, `0x10040` bench, `0x10000`
   nominal, plus the "extra delta on top of the link base" variants) and proves the hit by
   byte-comparing all 275 bytes against `software.bin`.
   ⚠️ Not guaranteed to be readable at idle: `mrd` of `.text` VAs returns `0x00000000` on
   cam-working-01. If `/roFs` reads back as zeros the tool says so explicitly; fall back to
   the `call_remote()` route (`firmware/scripts/usb_shell_enable.py:114`) to have the CPU do
   the store in its own context — immune to JTAG-side gating and cache-coherent by
   construction.
3. **Stage A dry run.** Install an *unmodified* repackage; camera must come back on `32.0.3`.
   This proves media, auto-detect, trigger and packaging before anything that matters changes.
4. **Enrolment install.** Stick with `redone.KEYSWAP.su` as `/upgrade/redone.su`, then:

   ```bash
   python3 firmware/scripts/live_keyswap.py write --port 2345 \
       --pem firmware/builds/build_32_v32.0.4_keyswap/live_red_pem.bin --allow-write
   ```

   It halts, writes, reads back, byte-compares and resumes; it aborts without writing if it
   cannot locate the slot, and refuses to claim success if the readback differs. Then on the
   camera: SYSTEM ▸ SETUP ▸ MAINTENANCE ▸ UPDATE SW. Splash must read **32.0.4**.

   The RAM patch does not survive a reboot, so do the write immediately before triggering
   the install — and if the camera power-cycles first, just run it again.
5. **Prove the chain is ours.** Build another trivial upgrade, sign it with our key, install it
   **with the JTAG pod unplugged**. If that works, the gate is permanently ours.

Camera must be idle — never recording. Halting during a record aborts the take.

---

## 4. Safety

- **Back up `~/.red1mx-signing/red1mx_upgrade_key.pem`.** Once a camera is enrolled with this
  key, losing it means no further self-signed upgrade can ever be installed on it, and you are
  back to the JTAG route.
- Keep the stock `redone.su` and the pristine `software.bin` (SHA-256 `416e148c…`).
- Because only one key is consulted, an enrolled camera **will no longer accept RED-signed
  packages**. The A/B bank holding the stock image is the practical rollback.
- A tempting refinement — put our key in the unused `WindRiver.pem` slot and flip the selector
  word at file offset `0x4` — would preserve RED's key in the image. **Not done deliberately:**
  that word sits at image+4 immediately after the `b +8`, exactly where a pre-`software.bin`
  bootloader would keep a header field, and that bootloader has never been dumped. Not worth
  the unknown on the reference camera without a NOR programmer.

## 5. Files

| Path | Role |
|---|---|
| `firmware/scripts/sign_upgrade.py` | sign/verify/recover; `selftest` is the acceptance gate |
| `firmware/scripts/patch_pubkey.py` | `show` / `format` / `patch` the `/roFs` key slots |
| `firmware/scripts/repackage_firmware.sh` | `--sig2/--sig4/--fpga` added for self-signed packages |
| `firmware/builds/build_32_v32.0.4_keyswap/` | built artifacts + `MANIFEST.txt` |
| `upgrade_install_analysis.md`, `upgrade_bypass_procedure.md` | superseded in part — see §0 |
