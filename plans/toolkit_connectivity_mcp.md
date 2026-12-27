<!-- TIER: T2 — see /TRUTH_TIERS.md -->
# Plan: Connectivity model + MCP for the r1mx toolkit (RS232 cable guide as first consumer)

## Context

Goal: produce a guide for building custom cables for the RS232 port on the RED ONE MX
(a **LEMO FGG 1B, 10-pin** connector wired to header **J5** on `cpu_io_board`). To write
that guide we must know *which J5 pin goes to what* — i.e. the electrical connectivity of
J5's pins to the RS232 transceiver, ground, power, and flow-control lines.

The question that prompted this: *do we need an MCP interface to query how components are
connected and the datasheet for a component?* Investigation of the toolkit shows the honest
answer is **the MCP is the cheap last mile; the real gap is that connectivity data has no
place to live and J5 has not been probed.**

Findings from the current codebase:

- **`r1mx.db` (SQLite) + the toolkit GUI** hold the real RE data: `boards`, `layers`,
  `objects` (type = component / pin / via / trace / pad / …), `components`
  (with `datasheet_id` FK), `component_pins`, `component_pinouts`,
  `component_measurements` (already has a `"continuity"` type), `datasheets`, and an
  `object_datasheets` link table. `toolkit/db.py` (~1800 lines) is the data-access layer.
- **`toolkit/mcp/server.py`** exposes 8 tools, but **every one is ChromaDB semantic search**
  (datasheets/firmware/gui/notes) or reads a separate `bom_master.csv`. **None read
  `r1mx.db`**, so the hand-identified components/pins/traces/vias are invisible to MCP, and
  `lookup_component` does not even hit the DB.
- **No connectivity model exists.** `objects.label` is documented as "ref designator *or*
  net name" and `properties` may hold a `net` field, but `properties LIKE '%net%'` returns
  **0 rows** — nets are unpopulated. There is no `nets` table and no edge table linking
  pin↔pin or pin↔trace↔via. The `"continuity"` measurement attaches to a single
  `component_id`, so it cannot express "J5 pin 3 → U7 pin 12".
- **J5** = component id 175, object_id 2415, board_id 2 (`cpu_io_board`), layer 1. It has
  **no part number and no pin objects yet.**

Decisions confirmed with the user:
1. **Scope:** build *reusable connectivity infrastructure* (data model + capture workflow +
   MCP), with the RS232 cable guide as the first consumer.
2. **Interface:** *extend the existing `r1mx` MCP server* with DB-backed tools (reuse `db.py`).
3. **Capture:** *multimeter continuity probing* of J5 is the ground-truth source of connectivity.

## Approach

Four layers, bottom-up. Each is independently testable.

### 1. Connectivity data model — `toolkit/db.py` (+ schema migration)

Add three tables (create via a `migrate_add_connectivity()` method following the existing
`migrate_add_object_datasheets` / `migrate_add_component_pinouts` pattern, and register it in
`_ensure_schema`):

- **`nets`** — `id, board_id REFERENCES boards, name, notes, created_at`; `UNIQUE(board_id, name)`.
  A named electrical node (e.g. `RS232_TX`, `GND`, `+3V3`).
- **`net_members`** — `net_id REFERENCES nets ON DELETE CASCADE, object_id REFERENCES objects
  ON DELETE CASCADE`; `PRIMARY KEY(net_id, object_id)`. Membership of pin/pad/via/trace
  objects in a net. A net can span J5 pin 3 → trace → via → U7 pin 12.
- **`continuity_probes`** — `id, board_id, from_object_id, to_object_id, ohms REAL,
  beeped INTEGER, net_id (nullable) REFERENCES nets ON DELETE SET NULL, notes, created_at`.
  Raw DMM evidence; nets are the consolidated logical view derived from / assigned over these.

New `db.py` methods (mirror the style of existing `save_measurement` / `add_pin` /
`get_pins_for_component`):
- `create_net(board_id, name, notes="")`, `get_or_create_net`, `list_nets(board_id)`,
  `add_net_member(net_id, object_id)`, `get_net_members(net_id)`, `get_object_net(object_id)`.
- `record_continuity_probe(board_id, from_object_id, to_object_id, *, ohms=None, beeped=False,
  net_id=None, notes="")`, `get_probes_for_object(object_id)`.
- `derive_nets_from_probes(board_id)` — union-find over `continuity_probes` (beeped or
  ohms < threshold) to auto-group connected objects into nets; idempotent helper used after
  bulk probing. Optional but recommended.

Tests: extend `toolkit/tests/` (pattern from `test_db.py` / `test_entity_mgmt.py`) with a
`test_connectivity.py` covering net CRUD, membership, probe recording, and union-find grouping.

### 2. Capture workflow — connectivity / connector probing

- **`toolkit/analysis/probe.py`**: add a connector-oriented probe definition. The existing
  `PROBE_STEPS` map and `ProbeStep` dataclass are per-passive-component; add a `"J"`
  (connector/header) entry whose steps walk the user through buzzing **each connector pin to
  candidate destinations** (GND plane, power rails, the RS232 transceiver pins, adjacent ICs)
  in continuity mode and recording the net name for each pin. Keep `parse_value` reuse for
  the ohms reading.
- **`toolkit/gui/dialogs/probe_wizard.py`** (or a sibling `connectivity_wizard.py` reusing its
  layout): add a mode for connectors that, instead of `save_measurement`, calls
  `add_pin` (to create J5's 10 pin objects if absent) then `record_continuity_probe` /
  `add_net_member` per pin. Reuse the queue/step/scene-highlight scaffolding already in
  `ProbeWizardDialog`. J5 currently has zero pin objects, so step 1 of this flow is "place the
  10 LEMO pins on the layer," then "buzz each pin and assign its net."

This is the manual, ground-truth path the user chose. Geometry-derived nets from traces/vias
are explicitly out of scope for now (the union-find helper can later ingest trace/via adjacency
if desired).

### 3. DB-backed MCP tools — `toolkit/mcp/server.py`

Instantiate a module-level `DB()` (import `from toolkit.db import DB`; reuse `REPO_ROOT`
already imported). Add `@mcp.tool()` functions to the **existing** `FastMCP("r1mx")` instance —
do **not** create a second server. Each resolves the board via `db.get_board_by_name` and the
component via `db.list_components` / `search_components`:

- `get_component(reference, board)` — ref, part_number, value, package, status, linked
  datasheet, pins, and recorded measurements. Reuses `get_pins_for_component`,
  `get_component_measurements`, `get_object_datasheets` / `find_datasheet`.
- `get_component_pins(reference, board)` — pin numbers/labels and the net each pin is on
  (`get_object_net`).
- `get_connections(reference, board)` — for each pin of the component, the net and all other
  objects on that net (so "where does J5 pin 3 go?" is answerable), plus raw
  `continuity_probes` evidence.
- `get_net(net_name, board)` — all member objects/pins of a net.
- `get_component_datasheet(reference, board)` — the linked datasheet `file_path` / `url`
  (this is the "datasheet for that component, if linked" the user asked about; the link
  already exists via `components.datasheet_id` + `object_datasheets`).
- `list_board_components(board)` — inventory with status.

Keep return values as the same human-readable formatted strings the existing tools produce.
Update the module docstring's tool list.

### 4. First consumer — RS232 LEMO FGG 1B cable guide

Once J5 is probed and nets are captured, generate the cable guide as a markdown doc under
`docs/` (alongside the existing docs tree). Contents:
- LEMO FGG 1B 10-pin connector pinout (the camera-side mating part = LEMO EGG 1B series plug).
- J5 pin → net → signal table, sourced from the MCP `get_connections`/`get_net` output.
- RS232 signal mapping (TX/RX/RTS/CTS/GND, logic levels at the transceiver vs. the connector),
  cross-referenced to the transceiver datasheet via `get_component_datasheet` /
  `search_datasheets`.
- Wiring diagrams for a DE-9 PC adapter cable and a USB-serial cable, including which pins to
  leave unconnected.

## Critical files

- `toolkit/db.py` — schema migration + net/probe access methods (the core change).
- `toolkit/mcp/server.py` — add DB-backed tools to the existing `FastMCP("r1mx")` instance.
- `toolkit/analysis/probe.py` — connector/continuity probe step definitions.
- `toolkit/gui/dialogs/probe_wizard.py` — connectivity capture mode (reuse existing scaffold).
- `toolkit/tests/test_connectivity.py` — new tests (follow `test_db.py` patterns).
- `docs/rs232_cable_guide.md` — the deliverable (written after J5 is probed).

## Verification

1. **Schema/DB:** run the new `test_connectivity.py` (`.venv/bin/python -m pytest
   toolkit/tests/test_connectivity.py`); confirm `sqlite3 r1mx.db ".tables"` shows `nets`,
   `net_members`, `continuity_probes`.
2. **Capture:** launch the toolkit GUI, open `cpu_io_board`, run the connectivity wizard on
   J5, place the 10 pins, buzz a couple to GND/power, and confirm rows land in
   `continuity_probes` / `net_members`.
3. **MCP:** restart the `r1mx` MCP server and call `get_component("J5","cpu_io_board")`,
   `get_connections("J5","cpu_io_board")`, and `get_net("GND","cpu_io_board")`; confirm the
   probed pins and their nets come back.
4. **End-to-end:** confirm the RS232 cable guide's J5 pin→signal table matches the MCP
   `get_connections` output and the transceiver datasheet.

## Notes / open items

- A full J5 probe session is a hardware (bench) step the user performs; the software here makes
  that capture possible and queryable.
- Geometry-derived nets (auto-tracing copper) are deliberately deferred; the union-find helper
  leaves room to add trace/via adjacency as a second evidence source later.