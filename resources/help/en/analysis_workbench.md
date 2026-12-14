# Post-Assembly Analysis Workbench

The Post-Assembly Analysis Workbench brings Sanger chromatograms, genome annotation, prophage mining, tail structure prediction, pan-genome comparison, and interactive genome browsing into a single 6-card hub with one-click downstream handoff.

- **Menu Path**: Left sidebar `Post-Assembly Analysis`.

---

## 1. Sanger Trace Analysis & Mutation Detection

- **Menu Path**: `Post-Assembly Analysis -> Sanger Trace Analysis`.
- **Steps**: Import `.ab1` chromatogram files and optionally load a reference sequence for alignment.
- **Outputs**: Four-color fluorescence trace viewer with per-base QV quality scores, automatic detection of SNVs and InDel frameshift double-peak regions, and dual-haplotype shift deconvolution to extract primary sequences.

---

## 2. Whole-Genome Structural & Functional Annotation

- **Menu Path**: `Post-Assembly Analysis -> Genome Annotation`.
- **Steps**: Pick a completed assembly job or upload FASTA, select sample type (phage / bacteria) and engine (`Prokka`, `Pharokka`, `Phold`, or `Prodigal`). The pipeline automatically supplements hypothetical protein calls via CDD/RPS-BLAST.
- **Outputs**: CDS, tRNA, and rRNA statistics plus standard `.gbk` / `.gff3` files, ready to send directly to `Genome Map Viewer` or `Phage Tail Structure Prediction`.

---

## 3. Prophage & Phage Discovery

- **Menu Path**: `Post-Assembly Analysis -> Prophage Discovery`.
- **Steps**: Import a bacterial host genome or assembled contigs FASTA, optionally toggle protein-gating verification, and start scanning.
- **Outputs**: Combines Stage 1.2 DNA detection with 200 bp SubBinRefiner boundary refinement to call prophage coordinates and breakpoints (ultra-long host genomes use chunked streaming with checkpoint recovery). Candidate phage sequences can be forwarded straight to annotation and structure prediction.

---

## 4. Phage Structure & Tail Morphology Prediction

- **Menu Path**: `Post-Assembly Analysis -> Phage Tail Structure Prediction`.
- **Steps**: Upload phage FASTA/annotation outputs or pass them from Annotation / Prophage Discovery.
- **Outputs**: Identifies tail sheath (TSP), MTP, TAP, TTPA/B, and Virfam neck modules to classify myovirus, siphovirus, podovirus, or non-tailed phages, and quantifies tape measure protein (TMP) polyX segments and tandem-repeat length rulers.

---

## 5. Multi-Sample Pan-Genome Comparison

- **Menu Path**: `Post-Assembly Analysis -> Pan-Genome Comparison`.
- **Steps**: Select 2 or more annotated genomes, set the protein homology identity threshold (default `0.5`), and run comparison.
- **Outputs**: Four analytical views:
1. **Population Landscape**: Evolutionary grouping and functional clustering.
2. **Cocktail Deduplication**: Flags near-clonal redundant isolates to help pick representative phages.
3. **Genome Architecture**: Core, accessory, and unique gene clusters plus structural differences.
4. **Biological Interpretation**: Receptor-binding protein (RBP) polymorphism comparisons and lysogeny/virulence safety flags.

---

## 6. Interactive Genome Sequence Map Viewer

- **Menu Path**: `Post-Assembly Analysis -> Genome Map Viewer`.
- **Steps**: Select a completed annotation task or upload local `.gbk` / `.gff3` files.
- **Outputs**: Switch between **Circular** and **Linear** views with strand-directional gene arrows, functional category coloring, GC content/skew tracks, smooth zoom, and keyword gene search.
