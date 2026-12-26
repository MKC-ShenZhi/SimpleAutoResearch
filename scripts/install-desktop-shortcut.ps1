<#
.SYNOPSIS
    Install or remove Windows Desktop and Start Menu shortcuts for SimpleAutoResearch.
.DESCRIPTION
    Creates windowless `.lnk` shortcuts pointing directly to `.venv\Scripts\pythonw.exe`
    with the bundled `desktop_icon.ico` and explicit `--project-root` / `--task-root`,
    so double-clicking launches the native desktop workbench cleanly with no terminal flash.
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [switch]$Desktop = $true,
    [switch]$StartMenu = $true,
    [switch]$Uninstall,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $ProjectRoot) {
    $ProjectRoot = $RepoRoot
}
$TaskRoot = Join-Path $ProjectRoot "runs"
$PythonW = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$IconPath = Join-Path $RepoRoot "src\simple_ar\desktop_icon.ico"

$DesktopShortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "SimpleAutoResearch.lnk"
$StartMenuDir = Join-Path ([Environment]::GetFolderPath("Programs")) "SimpleAutoResearch"
$StartMenuShortcut = Join-Path $StartMenuDir "SimpleAutoResearch.lnk"

$Targets = @()
if ($Desktop) { $Targets += $DesktopShortcut }
if ($StartMenu) { $Targets += $StartMenuShortcut }

if ($Uninstall) {
    foreach ($lnk in $Targets) {
        if (Test-Path $lnk) {
            if ($DryRun) {
                Write-Output "[DryRun] Would remove $lnk"
            } else {
                Remove-Item -Force $lnk
                Write-Output "Removed $lnk"
            }
        }
    }
    exit 0
}

if (-not (Test-Path $PythonW)) {
    throw "Expected virtual environment at $PythonW. Run `uv sync --locked --extra desktop` inside $RepoRoot first."
}

$Arguments = "-m simple_ar.desktop --project-root `"$ProjectRoot`" --task-root `"$TaskRoot`""

if ($DryRun) {
    foreach ($lnk in $Targets) {
        Write-Output "[DryRun] Would create $lnk -> $PythonW $Arguments (icon=$IconPath)"
    }
    exit 0
}

$Shell = New-Object -ComObject WScript.Shell
foreach ($lnk in $Targets) {
    $Parent = Split-Path -Parent $lnk
    if (-not (Test-Path $Parent)) {
        New-Item -ItemType Directory -Path $Parent -Force | Out-Null
    }
    $Shortcut = $Shell.CreateShortcut($lnk)
    $Shortcut.TargetPath = $PythonW
    $Shortcut.Arguments = $Arguments
    $Shortcut.WorkingDirectory = $ProjectRoot
    $Shortcut.Description = "SimpleAutoResearch Desktop Research Workbench"
    if (Test-Path $IconPath) {
        $Shortcut.IconLocation = "$IconPath,0"
    }
    $Shortcut.Save()
    Write-Output "Created shortcut: $lnk"
}
