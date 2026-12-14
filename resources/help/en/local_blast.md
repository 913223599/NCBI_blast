# Local BLAST & 16S Diversity

This module runs local multi-core NCBI BLAST+ alignments, supports inline/batch `Original Code` editing before export or preservation, performs 16S amplicon diversity profiling, and connects directly to batch strain preservation.

---

## 1. Single-Isolate Identification (5 BLAST+ Programs)

- **Menu Path**: Left sidebar `BLAST Analysis` (`Single Isolate` mode by default).
- **Steps**:
1. In the left **Sequence Input** panel, paste FASTA text directly or switch to **Batch Files** to select/drop one or more FASTA files.
2. In **Parameters**, configure:
   - **Program**: `Auto-detect`, or explicitly choose `blastn`, `blastp`, `blastx`, `tblastn`, or `tblastx`.
   - **Database**: Select a deployed reference database (`nt`, `nr`, `swissprot`, `refseq_rna`, `refseq_genomic`) or a custom local database.
   - **Thresholds**: Adjust `E-Value`, `Max Hits`, scoring matrix (`BLOSUM62` / `PAM30`), thread count, and low-complexity filtering.
3. Click **Run Alignment**.
- **Outputs**:
1. The results table displays Query ID, **Original Code**, top hit (species/strain/gene), identity, E-value, host, and biological context.
2. **Original Code Editing & Batch Paste**: Edit the `Original Code` column inline, or copy a column from Excel and paste directly into a cell to auto-fill consecutive rows. Values are preserved in CSV/Excel exports and preservation handoffs.
3. Use row-level or batch **AI Translation** for Chinese species/function descriptions, open **Hit List** for full alignments, or open **Visualization** for alignment schematics.

---

## 2. 16S Amplicon Diversity & rrnDB Copy-Number Correction

- **Menu Path**: `BLAST Analysis` -> switch top mode to `Diversity`.
- **Steps**:
1. Drag and drop Sangon third-generation 16S ZIP archives or single-molecule FASTQ files; the panel automatically detects independent sample counts.
2. Click **Start Diversity Analysis**.
3. The pipeline performs quality filtering, 16S taxonomic classification, and abundance normalization using the built-in **rrnDB (v5.10)** copy-number database.
- **Outputs**: Interactive per-sample relative abundance summaries, one-click taxonomy translation, and Excel report export.

---

## 3. Send Selected Isolates to Batch Preservation

- **Menu Path**: `BLAST Analysis` (Single Isolate results table).
- **Steps**:
1. Verify or fill the `Original Code` column, then check one or more target rows.
2. Click **Batch Preservation** above the table (or single-row **Preserve**).
- **Result**: Species taxonomy, `Original Code`, and FASTA sequences transfer directly into the **Batch Preservation Workbench**, automatically computing lab genus codes and freezer box slots.

---

## 4. Troubleshooting

- **Target database not found**: Check `Settings -> Local Databases` to confirm deployment status, or verify custom index files inside `database/`.
- **Improve speed**: Increase worker threads within the host's safe core budget and place large BLAST databases on an SSD.
