# r1mx — top-level verification aggregator.
#
# `make verify-all` re-establishes the project's T0 (verified) claims and enforces
# the truth-tier convention. See /TRUTH_TIERS.md. The rule there: a claim is only
# T0 if a reproducible check backs it, and that check lives here.

SRC := firmware/reverse/build_32/src
PY  := python3

.PHONY: verify-all tier-lint verify-fw verify-notes help

help:
	@echo "r1mx verification targets:"
	@echo "  make verify-all   - run every T0 check below (the source of truth)"
	@echo "  make tier-lint    - every note declares a <!-- TIER: Tx --> marker"
	@echo "  make verify-fw    - byte-exact firmware relink + per-unit match (needs toolchain)"
	@echo "  make verify-notes - re-index RE notes (tier-aware; needs ChromaDB up)"

## The full regression set. Add a target here the moment a claim is promoted to T0.
verify-all: tier-lint verify-fw
	@echo ""
	@echo "==> verify-all: all T0 checks passed."

## Convention gate — cheap, no toolchain needed. Fails if any note lacks a tier.
tier-lint:
	@echo "==> tier-lint"
	@$(PY) firmware/scripts/tier_lint.py

## Byte-for-bit firmware: relink the byte-exact units and assert == software.bin,
## plus per-unit byte match. Requires the Wind River GCC 3.4.4 toolchain container
## (firmware/reverse/build_32/toolchain/). This is the core T0 gate.
verify-fw:
	@echo "==> verify-fw (byte-exact relink + units)"
	$(MAKE) -C $(SRC) verify verify-units

## Re-index the tier-aware RE notes corpus (excludes T3/attic by default).
## Not part of verify-all (needs a running ChromaDB), but handy after doc edits.
verify-notes:
	@echo "==> re-indexing RE notes (tier-aware)"
	$(PY) firmware/scripts/index_notes.py
	$(PY) firmware/scripts/index_notes.py --status
