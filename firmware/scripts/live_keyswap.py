#!/usr/bin/env python3
"""
live_keyswap.py -- find (and optionally replace) the RSA public key the LIVE camera
trusts for firmware upgrades, over the JTAG/XMD GDB-stub bridge.

WHY THIS WORKS
--------------
The upgrade verifier (`verifyFile`, runtime 0x1B5FA8, lib/libflashutils/extract.c) does
NOT hold a cached trust anchor. On every call it does:

    keypath = (*(u32 *)0x00010004 == 0) ? "/roFs/Red.pem" : "/roFs/WindRiver.pem"
    BIO_new_file(keypath, "r"); PEM_read_bio_PUBKEY(...)

`/roFs` is an RFS1 read-only filesystem embedded in software.bin (file offset 0x672560)
and therefore resident in DRAM as part of the loaded image. So overwriting the PEM bytes
in DRAM, while the camera is idle, changes which signatures the very next upgrade will
accept -- without touching a single instruction and with signature verification still
fully switched on.

The replacement is byte-for-byte the same length (RSA-1024 SPKI PEM rendered in the
slot's exact layout -- see patch_pubkey.py), so the RFS1 directory node needs no edit.

RELOCATION
----------
Constants here are FILE offsets into software.bin. A live camera's load address varies
per unit (cam-working-01 D_text = 0x10180, bench = 0x10040) and QEMU loads at 0x10000.
Rather than trust any single formula, `find` SCANS the plausible candidates and proves
the hit by byte-comparing the whole 275-byte blob against the image on disk. That
readback is the address proof and the reachability proof at once.

SAFETY
------
Read-only by default -- `find`/`show` never write. `write` requires --allow-write AND an
idle camera AND typed operator confirmation, and it always reads back and byte-compares
before reporting success. Never run this during recording: halting the core aborts the
take. The write is a single DRAM store well below xmd_agent.tcl's ROM_FLOOR (0xf0000000),
so no flash or FPGA op is involved.

USAGE
-----
  # read-only: locate the live key slot and compare it to the image
  python3 firmware/scripts/live_keyswap.py find --port 2345

  # replace it (Phase 4 -- do this immediately before triggering UPDATE SW)
  python3 firmware/scripts/live_keyswap.py write --port 2345 \\
      --pem firmware/builds/build_32_v32.0.4_keyswap/live_red_pem.bin --allow-write
"""

import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rsp import RSP  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = REPO / "reverse/build_32/extracted/software.bin"

# /roFs key slots, as FILE offsets into software.bin.
SLOTS = {
    "Red.pem": (0x9D29A8, 275),          # the one the verifier actually uses
    "WindRiver.pem": (0x6726F0, 272),    # dead in this build
}
PEM_BEGIN = b"-----BEGIN PUBLIC KEY-----"

# Candidate load deltas to try, in order. `live = file_offset + delta`.
#   0x10180  cam-working-01 (working-camera-reloc)
#   0x10040  bench unit
#   0x10000  QEMU / nominal RAM_LOW_ADRS
#   0x20180/0x20040  in case D_text is an extra delta ON TOP of the 0x10000 link base
#   0        raw, in case the stub already reports relocated addresses
CANDIDATE_DELTAS = [0x10180, 0x10040, 0x10000, 0x20180, 0x20040, 0x0]


def resume(t):
    """Let the target run on, without waiting for a stop reply.

    RSP.cont() is 'continue and block until the next stop' -- correct for
    breakpoint work, wrong here: we halt, read/write memory, and then want the
    camera to simply carry on, so there is no stop event to wait for.
    """
    t.send("c")


def der_sha256(pem_bytes):
    """sha256 of the DER inside a PEM blob, tolerant of CRLF."""
    from cryptography.hazmat.primitives.serialization import (
        load_pem_public_key, Encoding, PublicFormat)
    key = load_pem_public_key(bytes(pem_bytes).replace(b"\r\n", b"\n"))
    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def locate(t, slot, image, deltas):
    """Return (delta, live_addr, blob) for the first delta whose bytes match the image."""
    off, length = SLOTS[slot]
    want = image[off:off + length]
    partial = []
    for d in deltas:
        addr = off + d
        try:
            blob = t.read_mem(addr, length)
        except Exception as exc:
            print(f"  delta 0x{d:<7x} live 0x{addr:08x}  read failed: {exc}")
            continue
        if blob == want:
            print(f"  delta 0x{d:<7x} live 0x{addr:08x}  EXACT MATCH ({length} bytes)")
            return d, addr, blob
        if blob.startswith(PEM_BEGIN):
            print(f"  delta 0x{d:<7x} live 0x{addr:08x}  PEM header present but bytes "
                  f"differ from the image -- key already swapped?")
            partial.append((d, addr, blob))
        elif set(blob) == {0}:
            print(f"  delta 0x{d:<7x} live 0x{addr:08x}  all zeros (region not "
                  f"readable at idle)")
        else:
            print(f"  delta 0x{d:<7x} live 0x{addr:08x}  no PEM "
                  f"(first bytes {blob[:8].hex()})")
    if partial:
        return partial[0]
    return None, None, None


def cmd_find(args):
    image = Path(args.image).read_bytes()
    off, length = SLOTS[args.slot]
    print(f"image : {args.image}")
    print(f"slot  : /roFs/{args.slot} @ file 0x{off:X}, {length} bytes")
    print(f"        image DER sha256 {der_sha256(image[off:off+length])}")
    print(f"\nscanning candidate load deltas on {args.host}:{args.port} ...")

    with RSP(host=args.host, port=args.port, allow_write=False) as t:
        t.interrupt()
        try:
            delta, addr, blob = locate(t, args.slot, image, CANDIDATE_DELTAS)
        finally:
            resume(t)

    if delta is None:
        print("\nNOT FOUND. Options, in order:")
        print("  * confirm the load delta with reloc_verify.py and pass --deltas")
        print("  * if every candidate read as zeros, /roFs is not reachable over JTAG at")
        print("    idle -- use the call_remote() route (usb_shell_enable.py:114) to have")
        print("    the CPU perform the store in its own context instead")
        return 1

    print(f"\nFOUND: /roFs/{args.slot} is live at 0x{addr:08x} (delta 0x{delta:x})")
    print(f"  live DER sha256 {der_sha256(blob)}")
    print("\nblob:")
    print("  " + blob.decode("latin1").replace("\r", "\\r").replace("\n", "\n  ").rstrip())
    return 0


def cmd_write(args):
    image = Path(args.image).read_bytes()
    off, length = SLOTS[args.slot]
    new = Path(args.pem).read_bytes()

    if len(new) != length:
        sys.exit(f"error: {args.pem} is {len(new)} bytes; /roFs/{args.slot} is exactly "
                 f"{length}. Render it with:\n"
                 f"  patch_pubkey.py format --pub <our_pub.pem> --slot {args.slot} "
                 f"--out {args.pem}")
    if not new.startswith(PEM_BEGIN):
        sys.exit(f"error: {args.pem} is not a PUBLIC KEY PEM")
    print(f"replacement: {args.pem} ({len(new)} bytes)")
    print(f"  DER sha256 {der_sha256(new)}")

    if not args.allow_write:
        sys.exit("refusing to write without --allow-write")

    deltas = ([int(d, 0) for d in args.deltas.split(",")]
              if args.deltas else CANDIDATE_DELTAS)

    with RSP(host=args.host, port=args.port, allow_write=True) as t:
        t.interrupt()
        try:
            print("\nlocating the live slot ...")
            delta, addr, blob = locate(t, args.slot, image, deltas)
            if delta is None:
                sys.exit("aborted: could not locate the live key slot (nothing written)")
            if blob == new:
                print(f"\nalready holds this key at 0x{addr:08x} -- nothing to do")
                return 0

            print(f"\nABOUT TO WRITE {length} bytes to 0x{addr:08x} on the LIVE camera.")
            print("  the camera must be IDLE and NOT recording.")
            reply = input('  type "write" to proceed: ').strip()
            if reply != "write":
                print("aborted by operator (nothing written)")
                return 1

            t.write_mem(addr, new)
            back = t.read_mem(addr, length)
        finally:
            resume(t)

    if back != new:
        print("\nWRITE VERIFY FAILED -- the slot does not read back as written.")
        diff = [i for i in range(length) if back[i] != new[i]]
        print(f"  {len(diff)} bytes differ, first at +0x{diff[0]:x}")
        print("  Likely D-cache staleness or a gated region. Do NOT run the upgrade.")
        print("  Fall back to the call_remote() route (usb_shell_enable.py:114).")
        return 1

    print(f"\nOK -- /roFs/{args.slot} at 0x{addr:08x} now holds our key "
          f"({der_sha256(back)[:16]}...).")
    print("The camera will accept upgrades signed by the matching private key until it")
    print("reboots. Trigger the install now:")
    print("  SYSTEM -> SETUP -> MAINTENANCE -> UPDATE SW")
    return 0


def main():
    # Shared options live on a parent parser so they work on either side of the
    # subcommand -- `find --port 1234` is what anyone actually types.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", default="127.0.0.1")
    common.add_argument("--port", type=int, default=2345,
                        help="2345 = XMD bridge (live camera), 1234 = QEMU gdbstub")
    common.add_argument("--image", default=str(DEFAULT_IMAGE))
    common.add_argument("--slot", default="Red.pem", choices=sorted(SLOTS))
    common.add_argument("--deltas", help="comma-separated load deltas to try instead "
                                         "of the built-in candidate list")

    ap = argparse.ArgumentParser(description=__doc__, parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("find", parents=[common],
                       help="READ-ONLY: locate the live key slot")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("write", parents=[common],
                       help="replace the live key (requires --allow-write)")
    p.add_argument("--pem", required=True,
                   help="exact-length PEM blob from patch_pubkey.py format")
    p.add_argument("--allow-write", action="store_true")
    p.set_defaults(func=cmd_write)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
