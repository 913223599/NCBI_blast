# Phage-Host Matching & Sheet Sync

This guide covers the full **Phage-Host Matching** workflow—from experiment plate design and 3-pass keyboard plate reading to inline UPGMA trees, cocktail coverage, phenotypic similarity inference, and incremental Tencent Docs sync.

---

## 1. Experiment Design & Plate Reading

- **Menu Path**: `Biobank -> Phage-Host Matching`.

### Panels & Experiment Plate Design
1. Click **+ New Panel** to create an experiment panel with name, description, assay method, and default metric. Selecting a panel displays its description in the top bar with inline editing and forwards it to Figure Studio.
2. In the **Experiment Design** tab, choose target hosts and phages, dish shape (square/round), spots per plate, and fill order, then preview and generate plates with well mappings.

### Plate Reading (3-Pass Keyboard Loop & Mouse Brushes)
Open the **Plate Reading** tab, pick a plate on the left, rotate or flip the view to match the physical dish, and record results:
1. **3-Pass Keyboard Loop (Recommended)**: A compact 3-step strip above the dish tracks **`1 Grade 0-5` -> `2 Halo H` -> `3 Turbid T`** (each pass traverses all assigned wells on the plate; click any pill to switch manually):
   - **Grade `0-5` Pass**: Press `0` (`-`, no lysis) through `5` (`CL`, clear lysis) to score and advance. Finishing the last well automatically wraps back to the first well in the `H` pass. Setting a well to `0`/`-` automatically clears its `H`/`T` flags.
   - **Halo `H` Pass**: Press `H` or `1` to mark a translucent halo (positive wells only; never fabricates mm values) or `0` to clear and advance. Finishing the last well wraps back to the first well in the `T` pass.
   - **Turbid `T` Pass**: Press `T` or `1` to mark a turbid/cloudy center (suspected temperate phenotype; positive wells only) or `0` to clear and advance.
   - **Unified Spacebar Gesture (All 3 Passes)**: **Short-press Space** skips the current well and advances; **Long-press Space (~450 ms)** marks the entire current step negative (`0-5` pass sets all wells to `-` and advances to `H`; `H` pass clears all `H` and advances to `T`; `T` pass clears all `T`).
   - **Step Jump & Submit**: Press `Enter` to jump step by step (`0-5 -> H -> T -> Save & Next Plate`); press `Ctrl+Enter` anytime to submit immediately.
2. **Mouse Brushes & Helpers**: The side panel retains 6 grade brushes and 2 mutually exclusive flag brushes (`H Halo`, `T Turbid Center`), arrow/`Tab` navigation, Well Reference table, Grading Guide (including dilution re-spotting guidance for `±` lysis-from-without and induction check notes for `T`), and Well Editor (void spots and drag-to-reorder).
3. **Read Timepoint**: Choose a plate-level `Read Timepoint` (`Unset / 18–24h / 48h Re-check`, persisted locally) above the submit button. `H`, `T`, and `read_timepoint` save inside structured `condition_json` and **never touch the Notes column**.

---

## 2. 2D Matching Matrix & Inline Clustered Trees

- **Menu Path**: `Phage-Host Matching -> 2D Matrix`.
1. **On-Demand Viewport & Density**: Switch across 6 metrics, replicate aggregation, host species/genus filter, Ultra/Compact/Comfortable density, and transpose view. Large matrices (e.g., 50x140+) automatically paginate via an on-demand viewport (default 30 rows x 40 cols) with one-click Expand All.
2. **Single-Button 4-State Tree Cycle (UPGMA)**: Click the **Cluster Tree** button in the toolbar to cycle **`Off -> Dual Tree -> Row Tree -> Col Tree`**. Row and column dendrograms embed directly beside rows and above column headers aligned to cell centers, with `Row.nwk` / `Col.nwk` export links.
3. **Cell Micro-Badges & Drawer**: Cells show `OD` (OD600 curve), `H` (halo flag or diameter), and `T` (turbid center) badges plus full tooltips. Click any cell to edit EOP, diameters, notes, or OD600 curves.

---

## 3. Coverage, Cocktail Design & Phenotypic Similarity

- **Menu Path**: `Phage-Host Matching -> Coverage & Genomics`.
1. **Host Coverage & Recommended Cocktail**: Configure minimum lysis score and EOP thresholds (replicates average valid metrics before calling positive, preventing 0-score false positives). Refractory strains group into a compact multi-column grid; greedy cocktail selection prunes redundant subsets, breaks ties by mean newly covered score, and surfaces equivalent substitutes, similar-profile alerts, and cross-genus notices.
2. **Wet-Lab Phenotypic Similarity & Receptor Inference**: Open the **Phenotype Similarity** sub-tab to switch between **Phage Similarity (tail-fiber/receptor)** and **Host Similarity (surface receptor)**. Adjust the combined similarity threshold (default `90%`) and minimum shared positives; UPGMA tree cutting prevents chaining artifacts. Inspect grouped clusters, expand pairwise comparisons with diff columns (`A Only` / `B Only`), and send clusters directly to Pan-Genome or Phylogenetics.
3. **Genomics & Plotting**: The sequencing readiness table follows the active species filter; click **Plot Host Range (Figure Studio)** to launch Figure Studio with matrix data and panel description prefilled.

---

## 4. Online Sheet Connectors & Incremental Sync

- **Menu Path**: `Biobank -> Online Docs & Connectors` (or toggle the inline sync bar on the Matching page).
1. **Tencent Docs Direct & LAN Remote QR Login**: Supports personal and enterprise Tencent Docs via URL auto-parsing, local browser QR login, and **LAN remote QR login**, plus Feishu Bitable, clipboard paste, and local `.xlsx`/`.csv`.
2. **Genus-Split Push & Dedicated Columns**: Pushing splits detail and matrix sheets by genus (`<Genus>-明细` + `<Genus>-矩阵`) with cell-level diff writes. Column 16 (`Notes`) remains untouched; `H`/`T` and `Read Timepoint` sync via dedicated column 18 (`表型标记`) and column 19 (`读板时点`), staying backward-compatible with legacy 17-column sheets.
3. **Incremental Pull Skipping Unchanged Rows**: Both manual commits and scheduled checks compare field-level changes and skip unchanged rows—preventing unnecessary full-table updates and redundant cloud Outbox writes—while saving local snapshots for offline audit.
