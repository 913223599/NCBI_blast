# Settings, Storage & Updates

All runtime parameters, database deployments, cloud sync, storage maintenance, language preferences, dictionaries, and software updates are centralized under `Settings`.

- **Menu Path**: Left sidebar bottom `Settings` (or the gear icon in the top-right bar).

---

## 1. AI & Translation

- **Menu Path**: `Settings -> AI & Translation`.
- **Configuration**: Select the translation model and save your `DashScope API Key` (stored strictly in local config). Add or remove custom model IDs in the Local AI Model Library. Once configured, AI Chinese translation is available in BLAST, 16S Diversity, and Sangon 16S pipelines.

---

## 2. Local Databases

- **Menu Path**: `Settings -> Local Databases`.
- **Overview**: Deploy, update, or cancel Pharokka, Phold, CheckV, CARD, DefenseFinder, CDD/Pfam, 16S/18S reference libraries, and NCBI Taxonomy (ETE4) (see `Local Database Deployment & Indexing`).

---

## 3. Cloud Database

- **Menu Path**: `Settings -> Cloud Database`.
- **Overview**: Sign in to the team auth service, test TiDB Cloud (`bacterial`/`viral`) connectivity, run idempotent migrations, monitor the real-time Outbox queue, trigger shadow push/read-only pull, reconcile conflicts, and export logical backups (see `Cloud Database & Multi-Device Sync`).

---

## 4. System Parameters (LAN Sharing & Headless Browser)

- **Menu Path**: `Settings -> System Parameters`.
- **LAN Service Sharing**: Enable `LAN Sharing` and apply to expose a local network URL for teammates on the same LAN (including remote QR login for Tencent Docs). Turning sharing off blocks all non-loopback requests automatically.
- **Headless Browser Health Check & Auto-Repair**: Inspect Playwright Chromium and system Edge/Chrome status and click **Check & Auto-Repair** to restore Tencent Docs direct sync and Sangon 16S web downloads.

---

## 5. Storage Maintenance & Local Data Directory

- **Menu Path**: `Settings -> Storage Maintenance`.
- **Local Data Storage Card**: Displays the active desktop user-data path (separated from the application install folder so portable upgrades never overwrite your data), sizes of `strain.db` and `sequences.db`, and a one-click Open Folder button.
- **Cache & Archive Cleanup**: Summarizes disk usage across results, temp caches, sync snapshots, and logs for safe selective cleanup.

---

## 6. Appearance & Bilingual Switch

- **Menu Path**: `Settings -> Appearance` (or the top-bar `中 / EN` button).
- **Usage**: Switch between Simplified Chinese and English—both interface labels and Help Center documentation switch immediately.

---

## 7. Dictionary Management

- **Menu Path**: `Settings -> Dictionary Management`.
- **Usage**: Browse and search ~69,000 built-in biomedical and taxonomic terms by rank, run online **NCBI Audit** to validate and refresh scientific names, and add, edit, or export custom entries.

---

## 8. Software Updates & Frontend Build Updates

- **Menu Path**: `Settings -> Software Updates` (or click the version badge at the bottom of the Settings sidebar).
- **Git Online Updates**: Displays the current version (single source of truth: root `version.json`), active branch, and latest commit; supports checking remote updates, pulling with Auto Stash, and guided merge-conflict recovery.
- **Frontend Build Update**: For LAN static deployments or after pulling frontend source updates, inspect the active static bundle directory, trigger an in-app local frontend rebuild with live build logs, and reload to apply.
