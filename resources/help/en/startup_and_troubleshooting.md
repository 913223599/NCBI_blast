# Startup, Deployment & Troubleshooting

This guide covers Windows one-click launch, desktop user-data isolation, Python dependency tiers, startup pre-checks, browser self-repair, and WSL2 troubleshooting.

---

## 1. One-Click Launch & Environment Check (`RUN_DEV_ELECTRON.bat`)

- **Entry Script**: `RUN_DEV_ELECTRON.bat` in the project root.
- **Normal Launch**:
1. Double-click or run `RUN_DEV_ELECTRON.bat` in a terminal.
2. The script detects or guides installation of Node.js, Python (3.13 recommended), and `uv`.
3. It automatically creates or self-heals `.venv` (including ABI recovery when copied across machines), installs required packages, verifies frontend/Electron dependencies, and launches the workstation.
- **Check-Only Mode (`--check-only`)**:
1. Run `RUN_DEV_ELECTRON.bat --check-only` from the project root.
2. It completes all environment checks, dependency syncing, and build validations without opening the desktop window—ideal for initial machine setup or CI verification.

---

## 2. Desktop User-Data Directory & Portable Protection

- Both the installer and portable desktop builds store business data (`strain.db`, `sequences.db`, sync snapshots, browser login profiles, and local configs) inside the OS user-data directory rather than the application binary folder, preventing accidental data loss when replacing portable builds or upgrading.
- Inspect the active data path and database sizes anytime under `Settings -> Storage Maintenance -> Local Data Storage`, and open the directory directly in File Explorer for backup.

---

## 3. Python Dependency Tiers & Pre-Launch Validation

Python dependencies are split into two manifests so machines without C++ compilers never fail startup:

- **Primary Manifest (`requirements.txt`)**: Core startup packages (`fastapi`, `uvicorn`, `pydantic`, `biopython`, `numpy`, `matplotlib`, `requests`, etc.) and functional extensions (`pandas`, `openpyxl`, `python-docx`, `playwright`, `pypinyin`, `scipy`, `networkx`, etc.).
- **Optional Manifest (`requirements-optional.txt`)**: Heavy scientific/ML packages that may require native compilation (`edlib`, `pyrodigal`, `scikit-learn`, `joblib`, `xgboost`, `onnx`, `torch`). When absent, affected heavy features degrade gracefully without blocking startup.
- **Startup Pre-Check**: Before starting FastAPI, the desktop shell runs a stdlib-only check via `src/utils/dependency_manifest.py`. If core modules are missing, run:

```cmd
.venv\Scripts\python.exe src\utils\verify_and_install_deps.py
```

---

## 4. Playwright Headless Browser & LAN Remote QR Login

Tencent Docs direct sync and Sangon 16S automated downloads rely on browser automation:

- **Location**: `Settings -> System Parameters -> Headless Browser Health Check & Auto-Repair`.
- **Steps**:
1. Check the status badge (`Ready`, `Needs Repair`, or `Disabled`) and active driver mode.
2. Keep `Enable Headless Browser` and `System Browser Fallback (Edge / Chrome)` checked, then click `Check & Auto-Repair`.
3. **LAN Remote QR Login**: When teammates access the workstation over LAN and need to sign in to Tencent Docs, they can trigger QR login directly from their browser—the server captures the headless login QR code and streams interactive account selection remotely.

---

## 5. WSL2 Troubleshooting

NGCS genome assembly, Prokka / Pharokka / Phold annotation, and selected phylogenetic tools run inside WSL2 (Ubuntu 22.04 LTS recommended):

- **Checklist**:
1. Run `wsl -l -v` in PowerShell and verify an Ubuntu distribution is running on VERSION `2`.
2. Run `setup_wsl.sh` from the project root if the bioinformatics environment has not been initialized.
3. Open `Settings -> Local Databases` and confirm required databases (Prokka, Pharokka, Phold, etc.) show `Ready`.
4. Place input sequencing files in ASCII-only paths without spaces to avoid cross-OS path escaping issues.
