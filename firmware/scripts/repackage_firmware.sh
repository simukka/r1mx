#!/usr/bin/env bash
# repackage_firmware.sh — Re-encrypt and repackage modified RED ONE MX firmware
#
# Takes a modified software.bin (e.g. the reconstructed `make relink` image), re-encrypts it,
# and produces a drop-in replacement redone.su ready to flash via SmartUpgrade.
#
# Usage:
#   ./scripts/repackage_firmware.sh [OPTIONS]
#
# Options:
#   --input PATH      Modified software.bin (default: reverse/build_32/extracted/software.bin)
#   --build-dir PATH  Directory with original redone.2 and redone.4 files
#                     (default: reverse/build_32/extracted)
#   --output PATH     Output redone.su path (default: /tmp/redone.su)
#   --sig2 PATH       Use this 128-byte RSA-1024/MD5 signature as redone.2 instead of
#                     the original. Required whenever --input is a MODIFIED image.
#   --sig4 PATH       Likewise for redone.4 (the FPGA payload signature). Needed when
#                     the camera will verify against a key other than RED's.
#   --fpga PATH       Replace redone.3 with AES(gzip(this fpga.bin)) instead of copying
#                     the original ciphertext.
#   --verify          Decrypt and verify the output before writing
#
# Produce signatures with:  firmware/scripts/sign_upgrade.py sign --key ... --data ... --out ...
#
# Camera installation:
#   1. Copy output redone.su to CF card: mkdir -p /mnt/cf/upgrade && cp redone.su /mnt/cf/upgrade/
#   2. Insert CF into camera and boot
#   3. SmartUpgrade() auto-detects upgrade/redone.su and applies it
#   4. Camera reboots with modified firmware
#
# Search order (camera checks all of these):
#   /tffs0/upgrade/redone.su    — internal NOR flash (highest priority)
#   /ata00:1/upgrade/redone.su  — CF card slot 0
#   /ata10:1/upgrade/redone.su  — CF card slot 1
#   /sdmc/upgrade/redone.su     — SD card
#   /usbd0/upgrade/redone.su    — USB mass storage
#
# Encryption:
#   Algorithm: AES-256-CBC with MD5 key derivation (OpenSSL -md md5 mode)
#   Key: M1H5gwOXh757rIRVY6Gj2tN080AYSX03
#   Format: gzip | openssl enc -e → redone.N file

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

PASS='M1H5gwOXh757rIRVY6Gj2tN080AYSX03'

# Defaults
INPUT="$REPO_ROOT/reverse/build_32/extracted/software.bin"
BUILD_DIR="$REPO_ROOT/reverse/build_32/extracted"
OUTPUT="/tmp/redone.su"
VERIFY=0
SIG2=""
SIG4=""
FPGA=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --input)     INPUT="$2"; shift 2 ;;
        --build-dir) BUILD_DIR="$2"; shift 2 ;;
        --output)    OUTPUT="$2"; shift 2 ;;
        --sig2)      SIG2="$2"; shift 2 ;;
        --sig4)      SIG4="$2"; shift 2 ;;
        --fpga)      FPGA="$2"; shift 2 ;;
        --verify)    VERIFY=1; shift ;;
        -h|--help)
            sed -n '2,40p' "$0" | grep '^#' | sed 's/^# \?//'
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

echo "[*] RED ONE MX — Firmware Repackager"
echo ""

# Validate inputs
if [[ ! -f "$INPUT" ]]; then
    echo "ERROR: input not found: $INPUT" >&2
    echo "  Run first: make -C reverse/build_32/src install" >&2
    exit 1
fi

echo "[*] Input software.bin:  $INPUT"
echo "    size: $(wc -c < "$INPUT") bytes"
echo "    sha256: $(sha256sum "$INPUT" | cut -d' ' -f1)"
echo ""

# Locate supporting files
# CORRECTED (see reverse/build_32/upgrade_install_analysis.md):
# redone.2: RSA-1024 SIGNATURE over the software payload (128 bytes)
# redone.3: I/O FPGA bitstream — AES-256-CBC( gzip(fpga.bin) ) — keep original
# redone.4: RSA-1024 SIGNATURE over the FPGA payload (128 bytes)
#
# WARNING: keeping the original redone.2 while replacing redone.1 with MODIFIED
# software yields a package that FAILS RSA verification on a real camera
# ("Verifying %s's signature..." -> "Verification Failure"). That recipe is valid
# only for repackaging the UNMODIFIED image.
#
# To install MODIFIED firmware, pass --sig2/--sig4 with signatures made by a key the
# camera trusts. The verifier (runtime 0x1B5FA8, lib/libflashutils/extract.c) reads its
# public key from /roFs/Red.pem at verify time, so the trusted key can be swapped either
# in the image being installed or in the live camera's DRAM over JTAG. See
# reverse/build_32/upgrade_keyswap.md.

check_file() {
    local path="$1"
    local label="$2"
    if [[ ! -f "$path" ]]; then
        echo "ERROR: $label not found: $path" >&2
        echo "  Decrypt original build_32_v32.0.3.zip first:" >&2
        echo "    cd firmware/builds && unzip build_32_v32.0.3.zip" >&2
        echo "    tar xf build_32_v32.0.3/redone.su -C reverse/build_32/extracted/" >&2
        return 1
    fi
    return 0
}

# Try to find redone.2/3/4 from the build dir or original extracted archive
ARCHIVE_DIR="$REPO_ROOT/builds/build_32_v32.0.3"
SRC_DIR=""
for d in "$BUILD_DIR" "$ARCHIVE_DIR" "$REPO_ROOT/reverse/build_32"; do
    if [[ -f "$d/redone.2" ]]; then
        SRC_DIR="$d"
        break
    fi
done

if [[ -z "$SRC_DIR" ]]; then
    echo "ERROR: Cannot find redone.2/3/4 (original encrypted components)." >&2
    echo "  Extract the original archive first:" >&2
    echo "    cd firmware/builds" >&2
    echo "    unzip build_32_v32.0.3.zip" >&2
    echo "    cd build_32_v32.0.3" >&2
    echo "    tar xf redone.su" >&2
    echo "    cp redone.2 redone.3 redone.4 $BUILD_DIR/" >&2
    exit 1
fi

echo "[*] Supporting files from: $SRC_DIR"
check_file "$SRC_DIR/redone.2" "redone.2 (RSA-1024 sig of software)" || exit 1
check_file "$SRC_DIR/redone.3" "redone.3 (I/O FPGA bitstream)" || exit 1
check_file "$SRC_DIR/redone.4" "redone.4 (RSA-1024 sig of FPGA)" || exit 1

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT

echo ""
echo "[*] Encrypting software.bin → redone.1 ..."
gzip -9 -c "$INPUT" | \
    openssl enc -e -aes-256-cbc -md md5 \
        -pass "pass:$PASS" \
        -out "$WORKDIR/redone.1"

echo "    redone.1 size: $(wc -c < "$WORKDIR/redone.1") bytes"

# redone.3 — FPGA payload: re-encrypt a supplied fpga.bin, else keep the original blob
if [[ -n "$FPGA" ]]; then
    echo "[*] Encrypting $FPGA → redone.3 ..."
    gzip -9 -c "$FPGA" | \
        openssl enc -e -aes-256-cbc -md md5 -pass "pass:$PASS" -out "$WORKDIR/redone.3"
else
    cp "$SRC_DIR/redone.3" "$WORKDIR/redone.3"
fi

# redone.2 / redone.4 — signatures
use_sig() {   # $1=override path  $2=fallback path  $3=dest  $4=label
    local src="${1:-$2}"
    if [[ ! -f "$src" ]]; then
        echo "ERROR: $4 not found: $src" >&2; exit 1
    fi
    local n; n="$(wc -c < "$src")"
    if [[ "$n" -ne 128 ]]; then
        echo "ERROR: $4 is $n bytes; an RSA-1024 signature must be exactly 128" >&2
        exit 1
    fi
    cp "$src" "$3"
    if [[ -n "$1" ]]; then
        echo "    $4: $src  (OURS)"
    else
        echo "    $4: $src  (original RED signature)"
    fi
}
echo ""
echo "[*] Signatures:"
use_sig "$SIG2" "$SRC_DIR/redone.2" "$WORKDIR/redone.2" "redone.2 (software)"
use_sig "$SIG4" "$SRC_DIR/redone.4" "$WORKDIR/redone.4" "redone.4 (FPGA)"

if [[ -z "$SIG2" ]]; then
    ORIG_IN_SHA="$(sha256sum "$INPUT" | cut -d' ' -f1)"
    if [[ "$ORIG_IN_SHA" != "416e148c9eb4b818bef004ebe6294dcbb1e74026604fdb964178fe9e2b65d9cd" ]]; then
        echo ""
        echo "    WARNING: --input is not the stock v32.0.3 image but redone.2 is RED's"
        echo "             original signature. This package WILL fail verification on a"
        echo "             stock camera. Pass --sig2 (and --sig4) to sign it yourself."
    fi
fi

echo ""
echo "[*] Packaging into redone.su ..."
(cd "$WORKDIR" && tar cf redone.su redone.1 redone.2 redone.3 redone.4)

if [[ $VERIFY -eq 1 ]]; then
    echo ""
    echo "[*] Verifying round-trip decrypt ..."
    VERIFY_DIR="$(mktemp -d)"
    tar xf "$WORKDIR/redone.su" -C "$VERIFY_DIR"

    openssl enc -d -aes-256-cbc -md md5 \
        -pass "pass:$PASS" \
        -in "$VERIFY_DIR/redone.1" | gunzip > "$VERIFY_DIR/software.verify.bin"

    ORIG_SHA="$(sha256sum "$INPUT" | cut -d' ' -f1)"
    VFY_SHA="$(sha256sum "$VERIFY_DIR/software.verify.bin" | cut -d' ' -f1)"
    rm -rf "$VERIFY_DIR"

    if [[ "$ORIG_SHA" == "$VFY_SHA" ]]; then
        echo "    [OK] Round-trip verified — sha256 matches"
    else
        echo "    [FAIL] SHA mismatch!" >&2
        echo "      original: $ORIG_SHA" >&2
        echo "      verified: $VFY_SHA" >&2
        exit 1
    fi
fi

cp "$WORKDIR/redone.su" "$OUTPUT"
echo ""
echo "[*] Output: $OUTPUT"
echo "    size: $(wc -c < "$OUTPUT") bytes"
echo "    sha256: $(sha256sum "$OUTPUT" | cut -d' ' -f1)"
echo ""
echo "[*] Camera installation:"
echo "    mkdir -p /mnt/cf/upgrade"
echo "    cp $OUTPUT /mnt/cf/upgrade/redone.su"
echo "    # Insert CF into camera and boot"
echo "    # SmartUpgrade() will detect and apply the firmware"
