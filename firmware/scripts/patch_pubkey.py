#!/usr/bin/env python3
"""
patch_pubkey.py -- swap the RSA public key the RED ONE MX upgrade verifier trusts.

BACKGROUND
----------
`software.bin` embeds an `RFS1` read-only filesystem (file offset 0x672560) that
the firmware mounts as `/roFs`. Two PEM public keys live in it:

    file 0x6726F0   /roFs/WindRiver.pem   272 bytes   (dead in this build)
    file 0x9D29A8   /roFs/Red.pem         275 bytes   <- verifies redone.2/.4

The verifier (runtime 0x1B5FA8, `lib/libflashutils/extract.c`) picks ONE of them
at runtime:

    keypath = (*(u32 *)0x00010004 == 0) ? "/roFs/Red.pem" : "/roFs/WindRiver.pem"

That selector word is zero in the shipped image (it sits at file offset 0x4, and
the image's first instruction `b +8` deliberately branches over it), so stock
Build 32 always trusts `/roFs/Red.pem`. The key is opened and parsed with
`PEM_read_bio_PUBKEY` INSIDE the verify call, every time -- there is no
boot-time trust-anchor cache. Replacing those bytes therefore changes which
signatures the camera accepts, both on disk and in live DRAM.

WHY THE LAYOUT IS DERIVED, NOT HARDCODED
----------------------------------------
The two slots are NOT formatted the same: `WindRiver.pem` uses LF throughout
(272 B) while `Red.pem` uses CRLF between the base64 body lines and LF on the
last one (275 B). The RFS1 directory node records each file's length, so a
replacement must be byte-for-byte the same size or the node has to be edited
too. This tool reads the original blob, learns its exact line terminators, and
re-emits our key with the identical layout -- which for any RSA-1024 SPKI key
(always 162 DER bytes -> 216 base64 chars) reproduces the length exactly.

USAGE
-----
  # emit our key formatted to match a slot (for the live JTAG write)
  patch_pubkey.py format --pub our_pub.pem --slot Red.pem --out our_red.pem.bin

  # build the patched image
  patch_pubkey.py patch --image software.bin --pub our_pub.pem \\
                        --slot Red.pem --bump-version 32.0.4 --out software.mod.bin

  # show what is currently in a slot
  patch_pubkey.py show --image software.bin
"""

import argparse
import base64
import hashlib
import sys
from pathlib import Path

# slot name -> (file offset, exact stored length)
SLOTS = {
    "WindRiver.pem": (0x6726F0, 272),
    "Red.pem": (0x9D29A8, 275),
}

# The word the verifier reads to choose a slot (runtime 0x10004 == file 0x4).
SELECTOR_OFFSET = 0x4

PEM_BEGIN = b"-----BEGIN PUBLIC KEY-----"
PEM_END = b"-----END PUBLIC KEY-----"

# Version string lives in the SYSTEM.VERSION.RED_RELEASE record.
VERSION_MARKER = b"ME=32.0.3#32"
VERSION_OFFSET = 0x64CC27          # marker start; the digit patched lands at 0x64CC2F,
                                   # matching the repo's known-good software.v32.0.4.bin


def split_pem(blob):
    """Return (header, [(b64line, terminator), ...], footer) from a PEM blob.

    Keeps every terminator exactly as it appears so the layout can be rebuilt.
    """
    if not blob.startswith(PEM_BEGIN):
        raise ValueError("blob does not start with a PUBLIC KEY PEM header")
    lines = []
    pos = 0
    while pos < len(blob):
        nl = blob.index(b"\n", pos) + 1
        raw = blob[pos:nl]
        body = raw.rstrip(b"\r\n")
        term = raw[len(body):]
        lines.append((body, term))
        pos = nl
        if body == PEM_END:
            break
    header = lines[0]
    footer = lines[-1]
    body = lines[1:-1]
    return header, body, footer


def b64_of_pubkey(pem_path):
    """Return the contiguous base64 of a PEM public key's DER."""
    from cryptography.hazmat.primitives.serialization import (
        load_pem_public_key, Encoding, PublicFormat)
    key = load_pem_public_key(Path(pem_path).read_bytes())
    n = key.public_numbers().n
    if n.bit_length() != 1024:
        raise ValueError(f"key is {n.bit_length()}-bit; the firmware needs RSA-1024 "
                         "(EVP_PKEY_size must be 128 so the 128-byte signature fits)")
    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii"), der


def reformat_to_slot(pub_pem, original_blob):
    """Render our public key using the ORIGINAL blob's exact byte layout."""
    header, body, footer = split_pem(original_blob)
    b64, der = b64_of_pubkey(pub_pem)

    orig_lens = [len(l) for l, _ in body]
    if sum(orig_lens) != len(b64):
        raise ValueError(
            f"base64 length mismatch: original body is {sum(orig_lens)} chars, "
            f"ours is {len(b64)} -- cannot preserve the slot size")

    out = bytearray()
    out += header[0] + header[1]
    pos = 0
    for (orig_line, term) in body:
        n = len(orig_line)
        out += b64[pos:pos + n].encode("ascii") + term
        pos += n
    out += footer[0] + footer[1]
    return bytes(out), der


def read_slot(image, slot):
    off, length = SLOTS[slot]
    blob = image[off:off + length]
    if not blob.startswith(PEM_BEGIN):
        raise ValueError(f"no PEM at file offset 0x{off:X}")
    return off, length, blob


def cmd_show(args):
    image = Path(args.image).read_bytes()
    print(f"image: {args.image}  ({len(image)} bytes)")
    selector = int.from_bytes(image[SELECTOR_OFFSET:SELECTOR_OFFSET + 4], "big")
    active = "/roFs/Red.pem" if selector == 0 else "/roFs/WindRiver.pem"
    print(f"selector word @0x{SELECTOR_OFFSET:X} (runtime 0x10004) = 0x{selector:08x}"
          f"  -> verifier uses {active}")
    for slot in SLOTS:
        off, length, blob = read_slot(image, slot)
        _, der = b64_of_pubkey_from_blob(blob)
        header, body, footer = split_pem(blob)
        terms = ",".join(repr(t.decode()) for _, t in body)
        print(f"\n/roFs/{slot}  @0x{off:X}  {length} bytes")
        print(f"  body lines : {[len(l) for l, _ in body]}  terminators {terms}")
        print(f"  DER sha256 : {hashlib.sha256(der).hexdigest()}")
        print("  " + blob.decode("latin1").replace("\r", "\\r").replace(
            "\n", "\n  ").rstrip())
    return 0


def b64_of_pubkey_from_blob(blob):
    from cryptography.hazmat.primitives.serialization import (
        load_pem_public_key, Encoding, PublicFormat)
    key = load_pem_public_key(blob.replace(b"\r\n", b"\n"))
    der = key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii"), der


def cmd_format(args):
    image = Path(args.image).read_bytes()
    off, length, blob = read_slot(image, args.slot)
    out, der = reformat_to_slot(args.pub, blob)
    if len(out) != length:
        sys.exit(f"error: produced {len(out)} bytes, slot is {length}")
    Path(args.out).write_bytes(out)
    print(f"wrote {args.out}: {len(out)} bytes, matches /roFs/{args.slot} "
          f"@0x{off:X} exactly")
    print(f"  DER sha256 {hashlib.sha256(der).hexdigest()}")
    return 0


def cmd_patch(args):
    image = bytearray(Path(args.image).read_bytes())
    orig = bytes(image)
    off, length, blob = read_slot(bytes(image), args.slot)

    new_pem, der = reformat_to_slot(args.pub, blob)
    if len(new_pem) != length:
        sys.exit(f"error: produced {len(new_pem)} bytes, slot is {length}")
    image[off:off + length] = new_pem
    changes = [(off, length, f"/roFs/{args.slot} public key")]

    if args.bump_version:
        marker_at = orig.find(VERSION_MARKER)
        if marker_at < 0:
            sys.exit(f"error: version marker {VERSION_MARKER!r} not found")
        if marker_at != VERSION_OFFSET:
            print(f"note: version marker at 0x{marker_at:X} "
                  f"(expected 0x{VERSION_OFFSET:X})")
        old = VERSION_MARKER[3:9]                      # b'32.0.3'
        new = args.bump_version.encode()
        if len(new) != len(old):
            sys.exit(f"error: version must stay {len(old)} bytes, got {len(new)}")
        vpos = marker_at + 3
        image[vpos:vpos + len(new)] = new
        changes.append((vpos, len(new), f"version {old.decode()} -> {args.bump_version}"))
        extra = orig.count(VERSION_MARKER)
        if extra > 1:
            print(f"note: {extra} copies of the version marker exist; patched the first")

    if len(image) != len(orig):
        sys.exit("internal error: image length changed")

    Path(args.out).write_bytes(bytes(image))

    diff = [i for i in range(len(orig)) if orig[i] != image[i]]
    print(f"wrote {args.out}")
    print(f"  length      : {len(image)} bytes (unchanged)")
    print(f"  sha256      : {hashlib.sha256(bytes(image)).hexdigest()}")
    print(f"  bytes changed: {len(diff)}")
    print("  ranges:")
    for coff, clen, what in changes:
        print(f"    0x{coff:07X} +{clen:<4} {what}")
    if diff:
        lo, hi = min(diff), max(diff)
        print(f"  all differing offsets fall in 0x{lo:X}..0x{hi:X}")
        expected = set()
        for coff, clen, _ in changes:
            expected.update(range(coff, coff + clen))
        stray = [i for i in diff if i not in expected]
        if stray:
            sys.exit(f"error: {len(stray)} bytes changed outside the intended "
                     f"ranges, first at 0x{stray[0]:X}")
        print("  verified: every changed byte lies inside an intended range")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    default_image = (Path(__file__).resolve().parents[1] /
                     "reverse/build_32/extracted/software.bin")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("show", help="show both key slots and the selector word")
    p.add_argument("--image", default=str(default_image))
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("format", help="render our key in a slot's exact byte layout")
    p.add_argument("--image", default=str(default_image))
    p.add_argument("--pub", required=True)
    p.add_argument("--slot", default="Red.pem", choices=sorted(SLOTS))
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_format)

    p = sub.add_parser("patch", help="write a key-swapped copy of software.bin")
    p.add_argument("--image", default=str(default_image))
    p.add_argument("--pub", required=True)
    p.add_argument("--slot", default="Red.pem", choices=sorted(SLOTS))
    p.add_argument("--bump-version", metavar="X.Y.Z",
                   help="also bump the 6-byte version string (e.g. 32.0.4)")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_patch)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
