# Cloud Database & Multi-Device Sync

The workstation integrates **TiDB Cloud** to keep biobank inventories and phage-host matching records synchronized across lab hosts. It uses a **local SQLite primary write + transactional Outbox async sync + bidirectional reconciliation** design, so all local operations stay fast and unaffected while offline.

- **Menu Path**: Left sidebar `Settings -> Cloud Database`.

---

## 1. Architecture (Single-Cluster Dual DB + Dedicated Auth Cluster)

1. **Dual Business Databases on One Cluster**:
   - **Bacterial DB (`bacterial`)**: Stores bacterial isolates, freezer topology, tube slot occupancies, bacterial sequences, preservation batches, analysis links, and attachment metadata.
   - **Viral & Matching DB (`viral`)**: Stores phage isolates, viral sequences, matching panels, experiment plates and wells, phage-host assays (including structured `condition_json` with `H`, `T`, and `read_timepoint`), and OD600 growth curves.
2. **Dedicated User Service Cluster (`auth`)**: Manages team account sign-in and cloud credentials. The workstation runs in standby offline mode by default and activates cloud sync automatically upon sign-in; credentials are never stored in version control.

---

## 2. Account Login & Connectivity Check

- **Steps**:
1. Open `Settings -> Cloud Database`, sign in with your team account credentials on the Account tab, or adjust cloud connection settings.
2. Click **Test Connectivity** to check TLS latency and table status on both `bacterial` and `viral` databases.
3. For a brand-new cloud database or after schema additions, run the **Idempotent Migrator** with `Dry-Run` enabled first to preview DDL statements before applying non-destructive table/column creation.

---

## 3. Real-Time Outbox Sync & Manual Push / Pull

1. **Real-Time Transactional Outbox**: Every local create/update/delete across ledgers, preservation batches, plates, plate readings, and incremental Tencent Docs pulls writes an Outbox event within the same SQLite transaction and dispatches asynchronously after commit with automatic backoff retry.
2. **Shadow Push (Local -> Cloud)**: Preview affected table row counts via `Dry-Run`, then push historical local records cleanly to the cloud.
3. **Read-Only Pull & Lossless Apply (Cloud -> Local)**: New lab machines can pull the latest biobank and matching dataset into local SQLite while preserving `condition_json`, physical freezer slots, and sequence links.

---

## 4. Bidirectional Reconciliation, Conflict Control & Backups

- **Reconciliation & Consistency Audit**: Compare local SQLite, TiDB Cloud, and Tencent Docs side by side to detect missing rows, sync-version drift, or field conflicts and heal discrepancies safely.
- **Logical Backups & Audit Logs**: Export logical snapshots before major push/pull or migration operations, and inspect timing, row counts, and error details in the audit panel.
