<#
.SYNOPSIS
    Detect and repair a Low integrity level label on the project tree.

.DESCRIPTION
    Sandboxing hosts (agent sandboxes, restricted runners) can relabel files with
    a "Low" mandatory integrity level, together with ACLs that only allow a
    synthetic SID to write.

    A Low-labelled executable is launched as a Low integrity process. Chromium
    then cannot initialise its profile/cache under %APPDATA% and aborts during
    startup: the process exits with 0x80000003 (STATUS_BREAKPOINT) and prints
    nothing at all - the main script never runs, so no application log is written.

    Furthermore, Chromium's renderer sandbox enables IMAGE_LOAD_NO_LOW_LABEL:
    even when electron.exe itself is Medium, any companion DLL/snapshot inside
    electron\dist (e.g. ffmpeg.dll, libEGL.dll, v8_context_snapshot.bin) carrying
    an inherited Low integrity label causes every sandboxed renderer process to
    crash immediately with 0x80000003 (-2147483645).

    Default behaviour checks and repairs launch-critical executables plus
    Chromium/Electron runtime directories (fast, typically < 300ms).
    Use -Full to re-label the whole project tree (slower, but cleans up everything).

.PARAMETER ProjectRoot
    Project root. Defaults to the parent of the directory holding this script.

.PARAMETER Full
    Re-label the entire project tree instead of only the launch-critical images.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\repair_integrity.ps1

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\repair_integrity.ps1 -Full
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [switch]$Full
)

$ErrorActionPreference = "Stop"

if (-not $ProjectRoot) {
    $scriptDir = $PSScriptRoot
    if (-not $scriptDir) { $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition }
    $ProjectRoot = Split-Path -Parent $scriptDir
}

# Executable images and sandbox-critical companion binaries.
$CriticalImages = @(
    "electron-shell\node_modules\electron\dist\electron.exe",
    "electron-shell\node_modules\electron\dist\ffmpeg.dll",
    "electron-shell\node_modules\electron\dist\libEGL.dll",
    "electron-shell\node_modules\electron\dist\libGLESv2.dll",
    "electron-shell\node_modules\electron\dist\d3dcompiler_47.dll",
    "electron-shell\node_modules\electron\dist\v8_context_snapshot.bin",
    "electron-shell\node_modules\electron\dist\icudtl.dat",
    "electron-shell\preload.js",
    ".venv\Scripts\python.exe",
    ".venv\Scripts\pythonw.exe",
    "tools\runtime\node\node.exe",
    "tools\runtime\python\python.exe",
    "tools\runtime\python\pythonw.exe",
    "tools\runtime\bin\uv.exe",
    "src\workbench\bin\FastTree.exe",
    "src\workbench\bin\muscle.exe",
    "src\workbench\bin\mafft.exe",
    "vendor\fasttree\FastTree.exe",
    "vendor\iqtree3\iqtree.exe",
    "vendor\MrBayes\mb.exe",
    "tools\miniconda\Scripts\conda.exe",
    "tools\miniconda\python.exe",
    "tools\ncbi_dist\bin\tree-tools\FastTree.exe",
    "tools\ncbi_dist\bin\tree-tools\muscle.exe",
    "tools\ncbi_dist\bin\sra-tools\prefetch.exe",
    "tools\ncbi_dist\bin\sra-tools\fasterq-dump.exe",
    "tools\ncbi_dist\bin\sra-tools\libwinpthread-1.dll"
)

# Runtime directories whose companion DLLs/resources must all be Medium for Chromium sandbox.
$CriticalRuntimeDirs = @(
    (Join-Path $ProjectRoot "electron-shell\node_modules\electron\dist")
)

# Also check any Playwright headless/Chromium binaries and their parent runtime dirs inside vendor\ms-playwright
$PlaywrightVendorRoot = Join-Path $ProjectRoot "vendor\ms-playwright"
if (Test-Path $PlaywrightVendorRoot) {
    Get-ChildItem -Path $PlaywrightVendorRoot -Recurse -File -Include "chrome.exe","chrome-headless-shell.exe" -ErrorAction SilentlyContinue | ForEach-Object {
        $CriticalImages += $_.FullName.Substring($ProjectRoot.Length + 1)
        if ($CriticalRuntimeDirs -notcontains $_.DirectoryName) {
            $CriticalRuntimeDirs += $_.DirectoryName
        }
    }
}

$ElectronExe = Join-Path $ProjectRoot "electron-shell\node_modules\electron\dist\electron.exe"

function Test-LowIntegrity([string]$Path) {
    if (-not (Test-Path $Path)) { return $false }
    $output = & icacls $Path 2>&1
    return (($output -join "`n") -match "Low Mandatory Level")
}

function Set-Medium([string]$Path) {
    try {
        & icacls $Path /setintegritylevel Medium 2>&1 | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

function Set-DirTreeMedium([string]$DirPath) {
    try {
        & icacls $DirPath /setintegritylevel "(OI)(CI)Medium" /T /C /Q 2>&1 | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

function Test-RuntimeDirHasLowIntegrity([string]$DirPath) {
    if (-not (Test-Path $DirPath -PathType Container)) { return $false }
    if (Test-LowIntegrity $DirPath) { return $true }
    $runtimeExts = @(".exe", ".dll", ".bin", ".pak", ".dat")
    $files = Get-ChildItem -Path $DirPath -File -ErrorAction SilentlyContinue | Where-Object {
        $runtimeExts -contains $_.Extension.ToLowerInvariant()
    }
    foreach ($file in $files) {
        if (Test-LowIntegrity $file.FullName) { return $true }
    }
    return $false
}

# ---- Full mode: re-label the whole tree (slow) -----------------------------
if ($Full) {
    Write-Host "[integrity] Full re-label of the project tree (this can take a few minutes)..."
    & icacls $ProjectRoot /setintegritylevel "(OI)(CI)Medium" /T /C /Q | Out-Null
    if (Test-LowIntegrity $ElectronExe) {
        Write-Host "[integrity][WARN] Repair incomplete. Run this script as Administrator."
        exit 1
    }
    Write-Host "[integrity] Full re-label completed."
    exit 0
}

# ---- Default mode: repair launch-critical images & Chromium runtime dirs ---
$watch = [Diagnostics.Stopwatch]::StartNew()

$lowImages = @()
foreach ($rel in $CriticalImages) {
    $imagePath = Join-Path $ProjectRoot $rel
    if (Test-Path $imagePath) {
        if (Test-LowIntegrity $imagePath) { $lowImages += $imagePath }
    }
}

$lowRuntimeDirs = @()
foreach ($dirPath in $CriticalRuntimeDirs) {
    if (Test-RuntimeDirHasLowIntegrity $dirPath) {
        $lowRuntimeDirs += $dirPath
    }
}

$rootIsLow = Test-LowIntegrity $ProjectRoot

if ($lowImages.Count -eq 0 -and $lowRuntimeDirs.Count -eq 0 -and -not $rootIsLow) {
    Write-Host "[integrity] Integrity labels are normal (Medium), nothing to repair."
    exit 0
}

Write-Host "[integrity][WARN] Low integrity label detected (images=$($lowImages.Count), runtimeDirs=$($lowRuntimeDirs.Count), rootLow=$rootIsLow)."
Write-Host "[integrity] Low-labelled Chromium binaries/DLLs cause 0x80000003 sandbox crashes."

foreach ($dirPath in $lowRuntimeDirs) {
    if (Set-DirTreeMedium $dirPath) {
        Write-Host "[integrity] Repaired runtime directory: $dirPath"
    }
}

foreach ($image in $lowImages) {
    if (Test-LowIntegrity $image) {
        if (Set-Medium $image) {
            Write-Host "[integrity] Repaired: $image"
        }
    }
}

# Give the project root an inheritable Medium label so newly created files are
# not downgraded again (non-recursive, so it stays fast).
try { & icacls $ProjectRoot /setintegritylevel "(OI)(CI)Medium" 2>&1 | Out-Null } catch { }

$watch.Stop()

$stillLow = @($lowImages | Where-Object { Test-LowIntegrity $_ })
$stillLowDirs = @($lowRuntimeDirs | Where-Object { Test-RuntimeDirHasLowIntegrity $_ })
if ($stillLow.Count -gt 0 -or $stillLowDirs.Count -gt 0) {
    Write-Host "[integrity][WARN] Repair failed for: $(($stillLow + $stillLowDirs) -join ', ')"
    Write-Host "[integrity][WARN] Run as Administrator, or use -Full for a whole-tree pass."
    exit 1
}

if (Test-LowIntegrity $ElectronExe) {
    Write-Host "[integrity][WARN] electron.exe is still Low. Try -Full as Administrator."
    exit 1
}

Write-Host "[integrity] Integrity repaired in $([math]::Round($watch.Elapsed.TotalMilliseconds)) ms."
exit 0
