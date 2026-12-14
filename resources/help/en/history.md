# Analysis History & Task Center

The workstation persists input configurations, run states, and output artifacts for every job, accessible through per-module history panels and the global Background Task Center.

---

## 1. BLAST Single-Isolate & 16S Diversity History

- **Menu Path**: Left sidebar `BLAST Analysis` -> click **History** on the left vertical rail.
- **Single-Isolate History**:
1. While in `Single Isolate` mode, the panel lists all BLAST jobs with status badges (`Queued`, `Running`, `Paused`, `Completed`, `Failed`, `Cancelled`).
2. Click any entry to reload the full results table; rename tasks, pause/resume/cancel active runs, or delete single/all records.
- **16S Diversity History**:
1. Switching top mode to `Diversity` switches the history list to archived 16S amplicon runs.
2. Click any archive to reload species abundance tables and rrnDB copy-number corrections, or delete old runs to reclaim space.

---

## 2. Other Module History Panels

- **Genome Assembly**: Left sidebar `Genome Assembly -> Assembly History` lets you refresh status, revisit N50/contig depth tables, or delete old runs.
- **Post-Assembly Analysis**: Annotation, Prophage Discovery, Tail Structure, and Pan-Genome modules each provide a dedicated history list for reloading outputs or forwarding to downstream modules.
- **Figure Studio**: In `Phylogenetic Tree & Multi-Ring Plots`, use the **History** tab to revisit past trees and ANI matrices; VIRIDIC and other figure tools can also pick completed tree or annotation runs directly as inputs.

---

## 3. Global Background Task Center (Queue & Cancellation)

- **Menu Path**: Click **Task Center** in the top-right bar (displays active task count).
- **Controls**:
1. View total running and queued counts across all modules.
2. Filter by compute engine (`All`, `Assembly`, `Annotation`, `Prophage`, `Phage Structure`, `Pan-Genome`, `Phylogenetics`, `BLAST`).
3. Click **Cancel** on running or queued tasks to terminate subprocesses or dequeue safely, or **Open Workspace** to jump directly to the owning module.
4. Click **Refresh** to sync live status, or **Clear Completed** to tidy finished entries without deleting output files on disk.

---

## 4. `results/` Output Directory

- Detailed outputs for every job are stored under `results/` inside the project or desktop data directory (for example, each BLAST task folder stores XML alignments, CSV tables, summaries, and `task_info.json`).
- Click **Open Folder** inside Assembly and other modules to jump directly to the output directory in File Explorer.
