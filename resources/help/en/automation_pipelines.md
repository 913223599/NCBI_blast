# Mail Annotation & Sangon 16S Pipelines

Automation Pipelines streamline recurring laboratory intake tasks by combining automated email attachment annotation with batch Sangon 16S sequencing order processing and strain preservation.

- **Menu Path**: Left sidebar `Automation Pipelines` (or via Dashboard card).

---

## 1. Automated Email Fetch -> Annotation -> Word Report -> SMTP Reply

- **Menu Path**: `Automation Pipelines -> Mail Annotation Reply`.
- **Steps**:
1. On first use, configure IMAP/SMTP server settings and authorization credentials (stored locally in protected config files).
2. Verify input attachment directory, output report directory, fetch lookback days, optional report notes, and delivery mode (`Reply per Config`, `Send Test to Self`, or `Annotate & Archive Only`).
3. Click **Test SMTP** to verify delivery or **Fetch Only** to preview incoming batches, then click **Run Pipeline**.
- **Outputs**: Fetches FASTA attachments over IMAP with SHA256 deduplication, runs genome annotation, generates `.docx` reports packaged into `.zip` archives, and replies automatically via SMTP. Use **Clean History** to prune old runs.

---

## 2. Sangon 16S Order Fetch / Claim, Alignment & Batch Preservation

- **Menu Path**: `Automation Pipelines -> Sangon 16S Alignment`.
- **Steps**:
1. Check the top status bar to confirm `Data Root`, `Local 16S DB` (deploy under `Settings -> Local Databases` if missing), and `Browser Download Folder` are ready. Changing Data Root migrates existing order directories; changing the download folder only switches the scan source.
2. **Acquire Sequencing Packages**: Click check for new orders to fetch via headless browser or interactive login; if you already downloaded `.zip` archives manually, the panel auto-detects unclaimed files for one-click **Claim Matched** or **Create & Claim All**.
3. **Batch Alignment, Original Code Editing & Export**: Extracts sequences, runs local 16S BLAST, and translates species names via dictionary/AI. The results table includes an editable **`Original Code`** column supporting inline editing and Excel column batch paste; values are preserved in exported CSV/Excel reports.
4. **One-Click Send to Batch Preservation**: Check target rows and click **Send Selected to Preservation** to transfer 16S FASTA sequences, species identifications, and `Original Code` directly into the Batch Preservation Workbench.
