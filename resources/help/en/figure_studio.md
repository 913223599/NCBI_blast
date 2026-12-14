# Phylogenetics & Figure Studio

Figure Studio directly consumes assembly, annotation, phage-host matching, and phylogenetic outputs from the workstation, combining an interactive phylogenetic tree builder/pruning workbench with 6 publication-grade scientific figure generators.

- **Menu Path**: Left sidebar `Figure Studio` (or via Dashboard cards).

---

## 1. Phylogenetic Tree Builder, Interactive Pruning & Multi-Ring Plots

- **Menu Path**: `Figure Studio -> Phylogenetic Tree & Multi-Ring Plots`.
- **Steps**:
1. Choose a workflow mode at the top: **Phage Taxonomy (8-Step Pipeline)** or **General Phylogenetics**.
2. **Input & Samples**: Upload or select protein/nucleotide sequences. In Phage Taxonomy mode, follow guided `0-1. ANI Pre-check` and `2. Reference & Outgroup` filtering.
3. **Model & Engine**: Choose MSA tool (`MAFFT` / `Muscle`), tree engine (`FastTree` / `IQ-TREE`, `TerL` marker gene, or proteome tree), and distance model.
4. **Interactive Tree Pruning & Undo**: Once built, select individual leaves or entire clades directly on the interactive tree to prune them cleanly (re-rendering topology and coupled tracks in real time), with multi-step snapshot undo/reset and pruned Newick export.
5. **Layouts & Delivery**: Preview circular multi-ring, 180-degree semicircle, composite dual-panel, and rectangular multi-track layouts; export vector **PDF / SVG**, high-DPI **PNG**, and standard **iTOL bundles**.

---

## 2. Six Publication-Grade Figure Generators

Click any card on the Figure Studio home screen (each tool includes a **Load Example** preview when no real dataset is loaded):

1. **VIRIDIC Bidirectional Similarity & ANI Matrix**: Reads Step 1 wgANI results with configurable item count and ANI exact-matrix limits, producing ICTV-standard dual-triangle heatmaps or tree-coupled ANI matrices.
2. **Single-Genome Circular & Linear Multi-Track Map**: Loads completed Pharokka/Prokka annotations or local `.gbk` files to render circular maps or LoVis4u-style linear tracks with GC Content, GC Skew, and non-overlapping key protein callouts.
3. **Comparative Genome Synteny Ribbon Plot**: Select 2–8 annotated genomes, pick LoVis4u highlight or clinker Bezier ribbon style, and set minimum protein identity (%) to compare conserved blocks, tail-fiber variation, and anti-defense loci.
4. **Intra-Species Nucleotide Diversity (Pi) Hotspot Plot**: Pick 1 coordinate reference genome and multiple comparison strains, configure sliding window and step size (bp), and locate hypervariable receptor-protein loci with a gene-function legend table.
5. **Protein-Sharing Network & Composition Waffle Chart**: Connects protein-cluster outputs or custom edge tables, colors nodes by ICTV viral family or host, and pairs a force-directed network with a 10x10 category waffle chart.
6. **Dual-Tree Host Range & Specificity Matrix**: Send directly from `Biobank -> Phage-Host Matching` (carrying panel notes and active filters) or paste/upload CSV/TSV matrices to plot dual-tree host-range heatmaps or diagonalized cocktail specificity matrices. Supports adaptive cell-value typography with decimal precision on large matrices, plus a **Show Non-Zero / Positive Values Only** toggle so sparse matrices stay clean and readable.

---

## 3. Styling, Export & BibTeX Citations

- **Layout & Palettes**: Adjust journal layout presets, color palettes (Nature/NPG, Lancet, Okabe-Ito, grayscale print), PNG DPI, and custom titles.
- **Interactive Preview**: Mouse-wheel zoom at cursor, drag to pan, double-click to fit, and one-click **PDF**, **SVG**, or **PNG** download.
- **BibTeX Citations**: Click **Citations (BibTeX)** in the top right to filter references by module and copy plain text or BibTeX entries.
