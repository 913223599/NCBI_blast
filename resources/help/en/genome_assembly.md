# NGCS Genome Assembly

The Genome Assembly module orchestrates an end-to-end serial pipeline over NGCS and WSL2 for bacterial and phage sequencing data—from raw read QC to assembly, circularization, and quality assessment.

---

## 1. Supported Sequencing Inputs

- **Menu Path**: Left sidebar `Genome Assembly` -> click **New** in the history panel to open the job form.
- **Input Formats**:
1. **Short-Read Paired-End (Illumina / MGI)**: Paired `R1/R2` FASTQ files (`.fastq`, `.fq`, `.fastq.gz`, `.fq.gz`) or sequencing ZIP archives.
2. **Long-Read (Nanopore / PacBio)**: Single-end long-read FASTQ files.
3. **Hybrid Assembly**: Import both paired short reads and long reads for hybrid assembly and polishing.

---

## 2. Pipeline Stages (Fastp -> NGCS -> QUAST)

- **Steps**:
1. Import sequencing files, enter a job name, and choose sequencing platform, organism type, NGCS assembly mode, and parallel thread count.
2. Under advanced options, set minimum contig length (bp) and enable **Fastp automatic adapter trimming & low-quality filtering**.
3. Submit the job and monitor real-time logs across three stages:
   - **Stage 1 (Fastp QC)**: Trims adapters and filters low-quality reads.
   - **Stage 2 (NGCS Assembly & Circularization)**: Builds assembly graphs, extends scaffolds, checks circular topology, and filters short fragments.
   - **Stage 3 (QUAST & Coverage Depth)**: Computes contiguity metrics and per-contig depth.
- **Outputs**:
1. Summary cards show contig count, total genome length, longest contig, N50, GC content, and circularity status.
2. The **Contig Breakdown** table reports length share, GC%, sequencing depth, and topology per contig.
3. Download FASTA, open the output folder in File Explorer, or send assembled contigs directly to `Post-Assembly Analysis`.

---

## 3. Persistent Queue Control (Cancel / Pause / Resume)

To prevent heavy assembly jobs from exhausting RAM or freezing the workstation, assemblies execute in a **strict serial persistent queue**:

- New submissions automatically enqueue while another job is active, showing queue position and the currently running task.
- **Cancel Queued Job**: Remove a waiting job directly from its queue card.
- **Pause / Resume Queue**: Pause dispatching subsequent queued tasks without interrupting the active job, and resume dispatching whenever ready.
- **Abort Running Job**: Click **Stop Assembly** to terminate the running subprocess cleanly.

---

## 4. CPU & Memory Core-Reservation Policy

- The workstation automatically calculates a safe concurrency budget from physical/logical CPU cores and free RAM, reserving cores and memory headroom for desktop responsiveness and preventing OOM kills.
- Lower the thread count manually if running other heavy software concurrently.
