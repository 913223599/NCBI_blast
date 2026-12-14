# Quick Start

**NCBI Bio-Station** is built for daily microbiology and bacteriophage laboratory workflows, integrating sequence alignment, genome assembly, functional annotation, publication-ready plotting, biobank & phage-host matching management, cloud sync, and automated pipelines.

---

## 1. Left Navigation Sidebar

The main sidebar is organized into 4 workflow groups. Click the collapse toggle at the bottom to hide or expand labels:

- **Workspace & Sequences**: `Dashboard` (key workflow shortcuts and library overview), `BLAST Analysis` (single-isolate identification, batch Original Code paste, and 16S amplicon diversity).
- **Genomics & Bioinformatics**: `Genome Assembly` (read QC and NGCS assembly), `Post-Assembly Analysis` (Sanger traces, genome annotation, prophage discovery, tail morphology prediction, pan-genome comparison, genome map viewer).
- **Figures & Biobank**: `Figure Studio` (phylogenetic tree builder/pruning and 6 publication figure tools), `Biobank` (8-card workbench: cryo topology, bacteria ledger, phage ledger, phage-host matching, online sheet sync, Zebra label printing, analytics, coding rules).
- **Automation & System**: `Automation Pipelines` (email auto-annotation and Sangon 16S orders), `Settings` (AI translation, local databases, TiDB Cloud sync, storage maintenance, frontend rebuild), `Help`.

---

## 2. Top Bar Shortcuts & Resource Monitor

The top bar stays accessible on every page:

1. **Quick Jump (`Ctrl+K`)**: Press `Ctrl+K` or click Quick Jump to open the global command palette. Type any module, sub-tool, or action keyword (e.g., `BLAST`, `matching`, `label`, `cloud`, `citation`, `settings`), select with arrow keys, and press `Enter`.
2. **CPU / RAM / GPU Monitor**: Shows real-time CPU load, logical cores and reserved-core concurrency budget, memory usage, and GPU compute/VRAM status. Click to refresh immediately.
3. **Background Task Center**: Open the drawer to inspect running and queued jobs across all engines, filter by engine, or safely cancel tasks.
4. **Service Status & Language Switch**: Click the status pill to re-check the local backend; click the language toggle (`中 / EN`) to switch instantly between Simplified Chinese and English (including this Help Center).
5. **Academic Citations (BibTeX)**: Open via `Ctrl+K` (`citation`) or the top-right button in `Figure Studio` to filter standard references by module and copy plain text or BibTeX entries.

---

## 3. Common Workflow Entry Points

1. **Strain or Plasmid Identification**: Open `BLAST Analysis` -> `Single Isolate` -> paste or upload FASTA sequences -> run BLAST. Edit or batch-paste `Original Code` directly in the results table, then send selected strains to batch preservation.
2. **16S Amplicon Diversity**: Open `BLAST Analysis` -> `Diversity` -> drop Sangon third-generation 16S ZIP archives or FASTQ files -> run rrnDB copy-number correction and export an Excel report.
3. **Raw Read Assembly**: Open `Genome Assembly` -> import paired-end short reads or long-read FASTQ -> run Fastp QC and NGCS assembly -> download FASTA or send directly to downstream analysis.
4. **Annotation & Phage Characterization**: Open `Post-Assembly Analysis` -> run `Genome Annotation`, `Prophage Discovery`, `Phage Tail Structure Prediction`, `Pan-Genome Comparison`, or `Genome Map Viewer`.
5. **Phylogenetics & Publication Figures**: Open `Figure Studio` -> build and interactively prune phylogenetic trees (with undo snapshots) or run any of the 6 figure generators -> export vector PDF/SVG or high-DPI PNG.
6. **Preservation, Labeling & Matching**: Open `Biobank` -> manage separated bacteria/phage ledgers and print Zebra GT820 tube labels; in `Phage-Host Matching`, design plates, run 3-pass keyboard plate reading (`0-5 -> H -> T`), view inline clustered trees, compute cocktail coverage, and infer phenotypic receptor similarity.
7. **Multi-Device Sync & Lab Automation**: Sync shared Tencent Docs sheets in `Online Docs & Connectors`, enable TiDB Cloud dual-database sync in `Settings -> Cloud Database`, and automate email annotation or Sangon 16S processing in `Automation Pipelines`.
