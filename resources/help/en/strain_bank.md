# Biobank & Cryo Storage

The Biobank Workbench supports daily bacterial and bacteriophage isolation and preservation through an **8-card workbench** covering 3D/2D cryo-freezer topology, separated bacteria & phage ledgers, phage-host matching, online sheet connectors, Zebra label printing, analytics, and genus coding rules.

---

## 1. Eight Workbench Cards

- **Menu Path**: Left sidebar `Biobank`.
- **Modules**:
1. **Freezer & Cryo Topology**: Four-level spatial management (Freezer -> Rack/Shelf -> Drawer -> Box) with 3D interactive animation, orange search highlight, and low-spec GPU quality presets.
2. **Bacteria Ledger & Intake**: Dedicated bacterial isolate search, quick intake, batch preservation, linked sequences, and `Lysed By N` bidirectional lysis counts.
3. **Phage Ledger & Intake**: Dedicated bacteriophage ledger managing optimal propagation host, initial isolation host, scientific-notation titer, passage records, and `Lyses N` bidirectional lysis counts.
4. **Phage-Host Matching**: Experiment plate design, 3-pass keyboard plate reading (`0-5 -> H -> T`), inline clustered tree matrix, cocktail coverage, and phenotypic similarity inference (see `Phage-Host Matching & Sheet Sync`).
5. **Online Docs & Connectors**: Sync with Tencent Docs (including LAN remote QR login), Feishu Bitable, clipboard paste, and local spreadsheets with incremental diff sync and snapshots.
6. **Label Printing Workbench**: Direct integration with **Zebra GT820** thermal label printers for batch preservation jobs or manual selections with live preview and copy control.
7. **Inventory Analytics Dashboard**: Summarizes freezer capacity, sample type distribution, geographic origin, sequencing readiness, and matching coverage.
8. **Genus Coding & Rules**: Manages 4-letter lab genus codes, real-time gap-slot statistics, and remote summary-sheet sync.

---

## 2. Four-Level Freezer Management & 3D Interactive View

- **Menu Path**: `Biobank -> Freezer & Cryo Topology` (opens in 3D view by default).
- **Key Controls**:
1. Click **+ Add Freezer** (or press `Ctrl+N`) to configure shelves, racks, drawers, and box grids (e.g., `9x9`, `10x10`).
2. Press `1` / `2` to switch between 2D planar topology and 3D view; press `<-` / `->` to cycle focus across multiple freezers.
3. **Five-Stage Physical Animation**: Click to open the door -> pull out a stainless rack -> pull out a single drawer -> lift and open a cryo box -> click occupied tubes to edit or empty slots for quick intake. Click empty canvas space or press `Esc` to step back cleanly.
4. **Orange Search Locate**: Search any sample in the sidebar and click **Locate**; the 3D scene animates door, rack, and box opening and marks the target tube slot with a **bright orange highlight**.
5. **3D Performance Quality Toggle**: Switch rendering quality (`High`, `Balanced`, `Low-Spec Smooth`) at the top of the 3D stage to keep integrated-GPU machines fluid during frequent box relocations; environments without WebGL automatically offer 2D fallback.
6. **Physical Naming**: Racks default to `<Freezer>-L<Level>-R<Rack>` (renamable to genus codes such as `HJBV`), boxes increment `AA`, `AB`, ..., and standard `10x10` slots use `01~100`. Inline renaming persists immediately in both 2D and 3D views.

---

## 3. Separated Bacteria / Phage Ledgers & Bidirectional Lysis Links

- **Menu Path**: `Biobank -> Bacteria Ledger` or `Phage Ledger`.
- **Search & Fields**:
1. Filter by standard code, original code, species, region, isolation source, host, intake date range, sequence length, or toggle `Missing Fields Only`.
2. **Phage-Specific Fields**: Inline editing and detail drawers strictly separate `Optimal Host` from `Initial Host` so updates never overwrite each other and round-trip cleanly with remote sheets.
3. **Bidirectional Lysis Links**: Bacteria rows show `Lysed By N` badges and phage rows show `Lyses N` badges; click any badge to inspect or manage linked matching assays.

---

## 4. Quick Intake, Import/Export & Analytics

- **Intake & Import**: Supports single quick intake, Excel/CSV batch import, FASTA/NCBI accession import, and the `+ Batch Preservation` workbench (see `Batch Preservation, Coding & Labels`).
- **Export & Inventory**: Select rows (including `Shift`-range select) to export `CSV`, `FASTA`, or `JSON`, or open `Inventory Analytics` for group reviews and capacity audits.
