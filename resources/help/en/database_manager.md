# Local Database Deployment & Indexing

This section explains how to deploy and update built-in local reference databases and how to build custom private BLAST+ databases with `makeblastdb`.

---

## 1. One-Click Reference Database Deployment

- **Menu Path**: Left sidebar `Settings -> Local Databases`.
- **Database Categories**:
Click **Refresh All** at the top to rescan `database/`. Six categories are managed:
1. **Phage Annotation & Analysis**: Pharokka, Phold, CheckV, INPHARED, ICTV VMR.
2. **Functional Annotation & AI Prediction**: Reference protein/genome libraries used by annotation pipelines.
3. **Domains & Signature Families**: CDD / Pfam domain and HMM profile libraries.
4. **AMR, Virulence & Defense**: CARD antimicrobial resistance and DefenseFinder anti-phage defense databases.
5. **16S/18S Reference Libraries**: NCBI 16S_ribosomal_RNA, Silva, and RDP.
6. **NCBI Taxonomy**: Local NCBI Taxonomy (ETE4) phylogenetic tree database.
- **Steps**:
1. Inspect disk size, last update time, and status (`Ready` or `Not Deployed`) for each item.
2. Click **Deploy** for uninstalled databases or **Check Update** for deployed ones (updating an existing library prompts confirmation to avoid accidental overwrites).
3. Monitor progress bars in real time or click **Cancel** to abort cleanly.
- **Result**: Once marked `Ready`, BLAST, 16S Diversity, Annotation, Phylogenetics, and Sangon 16S pipelines can query the database offline.

---

## 2. Custom FASTA Indexing (`makeblastdb`)

To index in-house genomes, plasmids, or isolate collections as private BLAST databases:

- **Prerequisite**: Ensure NCBI BLAST+ is installed and `makeblastdb` is available in your PATH.
- **Example Command** (run from project root, outputting into `database/`):

```cmd
makeblastdb -in custom_strains.fasta -dbtype nucl -title "Lab_Custom_Nucl" -out database\Lab_Custom_Nucl -parse_seqids
```

- Use `-dbtype nucl` for nucleotide databases and `-dbtype prot` for protein databases.
- **Result**: Refresh or reopen `BLAST Analysis -> Parameters -> Database` to select your custom library.

---

## 3. Storage Recommendations

- Place `database/` on a fast local SSD with ample free capacity to accelerate index lookups and BLAST searches.
- Large databases such as `nt`, `nr`, and Phold require substantial disk space—check free capacity before deploying.
