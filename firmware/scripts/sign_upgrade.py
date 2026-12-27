#!/usr/bin/env python3
"""
sign_upgrade.py -- sign / verify RED ONE MX `redone.su` upgrade signatures.

WHAT THE FIRMWARE ACTUALLY DOES (verified 2026-08-15 against software.bin)
--------------------------------------------------------------------------
The verifier is `lib/libflashutils/extract.c`, function at RUNTIME 0x1B5FA8
(file offset 0x1A5FA8) -- reachable in the Ghidra corpus as
`src/ghidra/0x001a5fa8_FUN_001a5fa8.c`. It is OpenSSL 0.9.8a `apps/dgst.c
-verify` logic:

    EVP_get_digestbyname("md5")            <- digest is MD5, NOT SHA-1
    BIO_new_file(keypath, "r")             <- keypath chosen at 0x1B6048:
                                                *(u32*)0x00010004 == 0 ? "/roFs/Red.pem"
                                                                      : "/roFs/WindRiver.pem"
    PEM_read_bio_PUBKEY(...)               <- key PARSED LAZILY, per call
    BIO_read(sigbio, sigbuf, EVP_PKEY_size)<- 128 bytes
    BIO_set_md(bmd, md5); BIO_push(bmd,in)
    ... stream the whole plaintext file through the digest BIO in 8 KB chunks ...
    EVP_DigestFinal -> RSA_verify(NID_md5, md, mdlen, sig, siglen, rsa)

    return 0 == VERIFIED OK, non-zero == failure.

So each signature is plain PKCS#1 v1.5 `md5WithRSAEncryption` over the FULLY
DECRYPTED AND DECOMPRESSED payload:

    redone.2 = RSA1024_MD5(software.bin)
    redone.4 = RSA1024_MD5(fpga.bin)

Both are signed by the SAME key, the one shipped as `/roFs/Red.pem` at file
offset 0x9D29A8 (runtime 0x9E29A8). The other embedded PEM, `/roFs/WindRiver.pem`
at file offset 0x6726F0, verifies neither -- it is dead in this build because the
selector word at runtime 0x10004 is zero.

WHY THE RSA MATH IS DONE BY HAND HERE
-------------------------------------
Modern OpenSSL/`cryptography` increasingly refuse MD5 signatures by policy. The
padding is trivial and doing it explicitly makes the exact bytes auditable --
which matters for a tool whose whole job is to reproduce a security check.

USAGE
-----
  # prove we reproduce the firmware's scheme (the acceptance gate)
  sign_upgrade.py selftest --package /path/to/redone.su

  # show the recovered PKCS#1 DigestInfo for a signature
  sign_upgrade.py recover --sig redone.2 --pub Red.pem [--data software.bin]

  sign_upgrade.py verify --sig redone.2 --pub Red.pem --data software.bin
  sign_upgrade.py sign   --key our_priv.pem --data software.bin --out redone.2
"""

import argparse
import hashlib
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]          # firmware/
DEFAULT_PACKAGE = REPO / "reverse/build_32/build_32_v32.0.3/upgrade/redone.su"

# AES-256-CBC password embedded at file 0xD43140 (runtime 0xD53140).
# Transport obfuscation only -- it is in the firmware in cleartext.
AES_PASS = "M1H5gwOXh757rIRVY6Gj2tN080AYSX03"

# PEM public keys embedded in the RFS1 romfs image inside software.bin.
# file offset -> (/roFs name, exact stored byte length)
EMBEDDED_KEYS = {
    0x6726F0: ("WindRiver.pem", 272),
    0x9D29A8: ("Red.pem", 275),
}
UPGRADE_KEY_OFFSET = 0x9D29A8       # the one that actually verifies redone.2/.4

# ASN.1 DigestInfo prefix for MD5 (RFC 8017 A.2.4):
#   SEQ { SEQ { OID 1.2.840.113549.2.5, NULL }, OCTET STRING(16) }
MD5_DIGESTINFO_PREFIX = bytes.fromhex("3020300c06082a864886f70d020505000410")

RSA_BITS = 1024
SIG_LEN = RSA_BITS // 8             # 128


# --------------------------------------------------------------------------
# key handling
# --------------------------------------------------------------------------
def load_pubkey(path):
    """Return (n, e) from a PEM SubjectPublicKeyInfo file."""
    from cryptography.hazmat.primitives.serialization import load_pem_public_key
    nums = load_pem_public_key(Path(path).read_bytes()).public_numbers()
    return nums.n, nums.e


def load_privkey(path):
    """Return (n, e, d) from a PEM private key file."""
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    key = load_pem_private_key(Path(path).read_bytes(), password=None)
    priv = key.private_numbers()
    return priv.public_numbers.n, priv.public_numbers.e, priv.d


# --------------------------------------------------------------------------
# PKCS#1 v1.5
# --------------------------------------------------------------------------
def md5_file(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def emsa_pkcs1_v15(digest, k):
    """Build the k-byte encoded message: 00 01 FF..FF 00 || DigestInfo(md5)."""
    t = MD5_DIGESTINFO_PREFIX + digest
    if k < len(t) + 11:
        raise ValueError("modulus too small for an MD5 PKCS#1 v1.5 signature")
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def i2osp(x, length):
    return x.to_bytes(length, "big")


def os2ip(b):
    return int.from_bytes(b, "big")


def rsa_sign_md5(data_path, n, e, d):
    k = (n.bit_length() + 7) // 8
    em = emsa_pkcs1_v15(md5_file(data_path), k)
    return i2osp(pow(os2ip(em), d, n), k)


def rsa_recover(sig, n, e):
    """Raw-RSA the signature back to its encoded message (the DigestInfo blob)."""
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        raise ValueError(f"signature is {len(sig)} bytes, modulus is {k}")
    return i2osp(pow(os2ip(sig), e, n), k)


def parse_em(em):
    """Split an encoded message into (padding_ok, digest_oid_ok, digest)."""
    if not em.startswith(b"\x00\x01"):
        return False, False, None
    try:
        sep = em.index(b"\x00", 2)
    except ValueError:
        return False, False, None
    if not all(c == 0xFF for c in em[2:sep]) or sep < 10:
        return False, False, None
    t = em[sep + 1:]
    if not t.startswith(MD5_DIGESTINFO_PREFIX):
        return True, False, t
    return True, True, t[len(MD5_DIGESTINFO_PREFIX):]


def rsa_verify_md5(data_path, sig, n, e):
    """Return (ok, detail) -- mirrors what RSA_verify(NID_md5, ...) decides."""
    em = rsa_recover(sig, n, e)
    pad_ok, oid_ok, digest = parse_em(em)
    if not pad_ok:
        return False, "PKCS#1 v1.5 padding invalid"
    if not oid_ok:
        return False, "DigestInfo is not md5WithRSAEncryption"
    actual = md5_file(data_path)
    if digest != actual:
        return False, f"digest mismatch: signed {digest.hex()} != actual {actual.hex()}"
    return True, f"md5={digest.hex()}"


# --------------------------------------------------------------------------
# package helpers
# --------------------------------------------------------------------------
def extract_embedded_pem(software_bin, offset):
    """Carve an embedded PEM out of software.bin at its known file offset."""
    data = Path(software_bin).read_bytes()
    name, length = EMBEDDED_KEYS[offset]
    blob = data[offset:offset + length]
    if not blob.startswith(b"-----BEGIN PUBLIC KEY-----"):
        raise ValueError(f"no PEM at file offset 0x{offset:X} in {software_bin}")
    return name, blob


def decrypt_payload(member_path, out_path):
    """AES-256-CBC(MD5 KDF) decrypt then gunzip, exactly as the camera does."""
    dec = subprocess.run(
        ["openssl", "enc", "-d", "-aes-256-cbc", "-md", "md5",
         "-pass", f"pass:{AES_PASS}", "-in", str(member_path)],
        capture_output=True, check=True)
    import gzip
    Path(out_path).write_bytes(gzip.decompress(dec.stdout))


def unpack_package(pkg, workdir):
    with tarfile.open(pkg) as tf:
        tf.extractall(workdir, filter="data")
    return {n: Path(workdir) / n for n in
            ("redone.1", "redone.2", "redone.3", "redone.4")}


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_recover(args):
    n, e = load_pubkey(args.pub)
    sig = Path(args.sig).read_bytes()
    em = rsa_recover(sig, n, e)
    pad_ok, oid_ok, digest = parse_em(em)
    print(f"modulus     : {n.bit_length()} bits, e={e}")
    print(f"recovered EM: {em.hex()}")
    print(f"padding     : {'OK' if pad_ok else 'INVALID'}")
    print(f"DigestInfo  : {'md5WithRSAEncryption' if oid_ok else 'not MD5'}")
    if digest is not None:
        print(f"signed md5  : {digest.hex()}")
    if args.data:
        print(f"actual md5  : {md5_file(args.data).hex()}  ({args.data})")
    return 0 if (pad_ok and oid_ok) else 1


def cmd_verify(args):
    n, e = load_pubkey(args.pub)
    ok, detail = rsa_verify_md5(args.data, Path(args.sig).read_bytes(), n, e)
    print(f"{'Verified OK' if ok else 'Verification Failure'} -- {detail}")
    return 0 if ok else 1


def cmd_sign(args):
    n, e, d = load_privkey(args.key)
    if n.bit_length() != RSA_BITS:
        sys.exit(f"error: key is {n.bit_length()}-bit; the firmware requires "
                 f"exactly {RSA_BITS} (EVP_PKEY_size must be {SIG_LEN})")
    sig = rsa_sign_md5(args.data, n, e, d)
    assert len(sig) == SIG_LEN
    Path(args.out).write_bytes(sig)
    print(f"wrote {args.out} ({len(sig)} bytes)  md5({args.data})="
          f"{md5_file(args.data).hex()}")
    ok, detail = rsa_verify_md5(args.data, sig, n, e)
    print(f"self-check: {'Verified OK' if ok else 'FAILED'} -- {detail}")
    return 0 if ok else 1


def cmd_selftest(args):
    """Acceptance gate: reproduce the firmware's check on RED's own package."""
    pkg = Path(args.package)
    if not pkg.exists():
        sys.exit(f"error: package not found: {pkg}")
    failures = []
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        m = unpack_package(pkg, td)
        print(f"package: {pkg}")
        for k, v in m.items():
            print(f"  {k}: {v.stat().st_size} bytes")

        print("\ndecrypting payloads (AES-256-CBC + gunzip)...")
        decrypt_payload(m["redone.1"], td / "software.bin")
        decrypt_payload(m["redone.3"], td / "fpga.bin")
        sw_sha = hashlib.sha256((td / "software.bin").read_bytes()).hexdigest()
        print(f"  software.bin sha256 = {sw_sha}")
        if not sw_sha.startswith("416e148c"):
            failures.append("software.bin sha256 does not match the known-good image")

        print("\ncarving the embedded /roFs PEMs out of software.bin...")
        keys = {}
        for off in sorted(EMBEDDED_KEYS):
            name, blob = extract_embedded_pem(td / "software.bin", off)
            p = td / name
            p.write_bytes(blob)
            keys[name] = p
            print(f"  0x{off:07X}  /roFs/{name:<14} {len(blob)} bytes")

        print("\nverify matrix (which key signs what):")
        expect = {
            ("Red.pem", "redone.2"): True,
            ("Red.pem", "redone.4"): True,
            ("WindRiver.pem", "redone.2"): False,
            ("WindRiver.pem", "redone.4"): False,
        }
        for kname, kpath in keys.items():
            n, e = load_pubkey(kpath)
            for sig_name, data_name in (("redone.2", "software.bin"),
                                        ("redone.4", "fpga.bin")):
                ok, detail = rsa_verify_md5(td / data_name,
                                            m[sig_name].read_bytes(), n, e)
                want = expect[(kname, sig_name)]
                mark = "ok " if ok == want else "!! "
                print(f"  {mark}{kname:<14} {sig_name} vs {data_name:<13} -> "
                      f"{'Verified OK' if ok else 'Verification Failure'}")
                if ok != want:
                    failures.append(
                        f"{kname}/{sig_name}: expected "
                        f"{'pass' if want else 'fail'}, got "
                        f"{'pass' if ok else 'fail'}")

        print("\nnegative control (flip one bit of redone.2):")
        n, e = load_pubkey(keys["Red.pem"])
        bad = bytearray(m["redone.2"].read_bytes())
        bad[64] ^= 0x01
        ok, detail = rsa_verify_md5(td / "software.bin", bytes(bad), n, e)
        print(f"  {'!! ' if ok else 'ok '}bit-flipped signature -> "
              f"{'Verified OK' if ok else 'Verification Failure'} ({detail})")
        if ok:
            failures.append("a bit-flipped signature still verified")

        print("\nnegative control (flip one byte of the payload):")
        tampered = td / "software.tampered.bin"
        buf = bytearray((td / "software.bin").read_bytes())
        buf[0x64CC2F] = ord("4")            # the version byte, 32.0.3 -> 32.0.4
        tampered.write_bytes(buf)
        ok, detail = rsa_verify_md5(tampered, m["redone.2"].read_bytes(), n, e)
        print(f"  {'!! ' if ok else 'ok '}version-bumped payload -> "
              f"{'Verified OK' if ok else 'Verification Failure'}")
        if ok:
            failures.append("a modified payload still verified")

        print("\nround-trip (sign with a throwaway key, verify with its public half):")
        from cryptography.hazmat.primitives.asymmetric import rsa as _rsa
        from cryptography.hazmat.primitives import serialization as _ser
        tmpkey = _rsa.generate_private_key(public_exponent=65537, key_size=1024)
        kp = td / "throwaway.pem"
        kp.write_bytes(tmpkey.private_bytes(
            _ser.Encoding.PEM, _ser.PrivateFormat.TraditionalOpenSSL,
            _ser.NoEncryption()))
        tn, te, tdd = load_privkey(kp)
        sig = rsa_sign_md5(td / "software.bin", tn, te, tdd)
        ok, detail = rsa_verify_md5(td / "software.bin", sig, tn, te)
        print(f"  {'ok ' if ok else '!! '}signature is {len(sig)} bytes -> "
              f"{'Verified OK' if ok else 'FAILED'}")
        if not ok or len(sig) != SIG_LEN:
            failures.append("round-trip sign/verify failed")

    print()
    if failures:
        print("SELFTEST FAILED:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("SELFTEST PASSED -- this tool reproduces the firmware's verify exactly.")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("selftest", help="acceptance gate against RED's own package")
    p.add_argument("--package", default=str(DEFAULT_PACKAGE))
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("recover", help="raw-RSA a signature and show its DigestInfo")
    p.add_argument("--sig", required=True)
    p.add_argument("--pub", required=True)
    p.add_argument("--data", help="optional: also print this file's md5")
    p.set_defaults(func=cmd_recover)

    p = sub.add_parser("verify", help="verify a signature over a payload")
    p.add_argument("--sig", required=True)
    p.add_argument("--pub", required=True)
    p.add_argument("--data", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("sign", help="sign a payload with our RSA-1024 private key")
    p.add_argument("--key", required=True)
    p.add_argument("--data", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_sign)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
