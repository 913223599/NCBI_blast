# Batch Preservation, Coding & Labels

This guide covers the lab's 4-letter genus coding formula, 3-tubes-per-strain (33 strains/box) cryo layout, gap-first numbering, separated bacteria/phage batch preservation, Tencent Docs write-back, and Zebra GT820 label printing.

---

## 1. Four-Letter Lab Genus Coding Formula

- **Menu Path**: `Biobank -> Genus Coding & Rules`.
- **Formula**:
1. Standard bacterial genera use a **4-letter uppercase code**: `[2 initials from Chinese genus name] + B + [1st letter of Latin genus]` (e.g., `HJBV` for *Vibrio*, `QDBA` for *Aeromonas*, `DCBE` for *Escherichia*, `SMBS` for *Salmonella*).
2. Corresponding phage genera replace the 3rd letter `B` with `P` (e.g., `HJPV`, `SMPS`).
3. Unclassified or miscellaneous isolates use the **2-letter code** `ZJ`.
- **Auto-Derivation**: Backed by the genus rule table and the ~69,000-entry biomedical dictionary, new genera automatically receive a suggested 4-letter code via `pypinyin`, which can be registered and re-calculated immediately.

---

## 2. Source Flags & Strain Code Format

- **Standard Code Format**: `<GenusCode><4-digit serial>` (e.g., `HJBV0001`, `HJPV0035`, `ZJ0001`).
- **Source Flags (5 categories, column 2 of the intake sheet)**:
1. `-` (Default): Routine in-house lab isolation.
2. `B` (Bought): Commercial reference strains (e.g., ATCC, CICC).
3. `G` (Gift): Gifted by external labs or collaborators.
4. `P` (Product): Re-isolated from existing products.
5. `T` (Special): Special isolates or original stock tubes (note reason in Remarks / Original Code).

---

## 3. Three Tubes per Strain, 33 Strains per Box & Gap-First Allocation

- **Location Format**: `<Prefix>-<2-letter Box>-<Start~End Slot>` (e.g., `HJBV-AA-01~03`).
- **Layout Rules**:
1. In a standard `10x10` cryo box (100 wells), each strain occupies **3 consecutive slots** (`01~03` ... `97~99`), giving **33 strains (99 tubes) per box**. Well `100` is reserved empty as an orientation landmark; strains never split across boxes.
2. Once a box reaches 33 strains, the 2-letter box code advances (`AA`, `AB`, `AC`, ...).
3. **Gap-First Numbering**: Before appending past the highest serial number, the allocator prioritizes refilling intermediate vacated serial numbers and pre-reserved empty slots.
4. **Batch Validation**: Enforces zero slot collisions, scientific-notation phage titers (e.g., `1.0e9 PFU/mL`), and independent `Optimal Host` / `Initial Host` storage.

---

## 4. Running Batch Preservation & Sheet Write-Back

- **Launch Entry Points**:
1. **From BLAST Single-Isolate Results**: Edit/paste `Original Code`, check target strains, and click **Batch Preservation**.
2. **From Sangon 16S Pipeline**: Edit/paste `Original Code`, check isolates, and click **Send to Preservation** (carries 16S FASTA automatically).
3. **From Bacteria / Phage Ledgers**: Click **+ Batch Preservation** and add isolates manually.
- **Numbering & Commit**:
1. Pick the target online sheet connector and keep **Pull Remote Before Allocation** checked so occupied codes and slots are up to date.
2. Fill shared metadata (source flag, intake date, region, isolation source, host, optimal temperature) and click **Apply to All**.
3. Click **Confirm Preservation** to commit locally, enqueue cloud Outbox sync, and write back to the corresponding Tencent Docs sheet. If remote write-back fails due to network or read-only permissions, the workbench generates standard TSV for one-click copy/paste or later **Retry Write-Back**.

---

## 5. Zebra GT820 Label Printing Workflow

- **Menu Path**: `Biobank -> Label Printing Workbench` (or jump directly from `Preservation History & Print Jobs`).
- **Steps**:
1. Select a preservation batch or pick individual samples from the bacteria/phage ledgers.
2. Inspect the live label preview (sample code, species/host, box location, date, barcode/QR), set copies per strain (default 3 tubes), and select the **Zebra GT820** printer/port.
3. Click **Print Now** to send ZPL/driver jobs and log the print batch, or export label JSON for offline printing.
