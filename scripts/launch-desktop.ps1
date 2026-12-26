<#
.SYNOPSIS
    One-click Windows launcher for the SimpleAutoResearch Desktop Workbench.
.DESCRIPTION
    Resolves the project virtual environment (`.venv\Scripts\pythonw.exe` or
    `.venv\Scripts\python.exe`), falls back to `uv run`, and launches the
    native desktop window with zero lingering PowerShell console when run
    without `-Check` or `-Console`.
#>
[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [string]$TaskRoot = "",
    [switch]$Browser,
    [switch]$Check,
    [switch]$Console
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $ProjectRoot) {
    $ProjectRoot = $RepoRoot
}
if (-not $TaskRoot) {
    $TaskRoot = Join-Path $ProjectRoot "runs"
}

$LaunchArgs = @("-m", "simple_ar.desktop", "--project-root", $ProjectRoot, "--task-root", $TaskRoot)
if ($Browser) { $LaunchArgs += "--browser" }
if ($Check) { $LaunchArgs += "--check" }

$VenvPythonW = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$GuiScript = Join-Path $RepoRoot ".venv\Scripts\simple-ar-desktop-gui.exe"

$env:PYTHONPATH = Join-Path $RepoRoot "src"

if ($Check -or $Console) {
    if (Test-Path $VenvPython) {
        & $VenvPython @LaunchArgs
        exit $LASTEXITCODE
    }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv run simple-ar-desktop --project-root $ProjectRoot --task-root $TaskRoot @($(if ($Browser) { "--browser" }), $(if ($Check) { "--check" }))
        exit $LASTEXITCODE
    }
    throw "No Python virtual environment found at $VenvPython and 'uv' is not on PATH. Run: uv sync --locked --extra desktop"
}

if (Test-Path $VenvPythonW) {
    Start-Process -FilePath $VenvPythonW -ArgumentList $LaunchArgs -WorkingDirectory $ProjectRoot -WindowStyle Hidden
    exit 0
}
if (Test-Path $GuiScript) {
    $ExeArgs = @("--project-root", $ProjectRoot, "--task-root", $TaskRoot)
    if ($Browser) { $ExeArgs += "--browser" }
    Start-Process -FilePath $GuiScript -ArgumentList $ExeArgs -WorkingDirectory $ProjectRoot
    exit 0
}
if (Get-Command simple-ar-desktop-gui -ErrorAction SilentlyContinue) {
    Start-Process -FilePath "simple-ar-desktop-gui" -ArgumentList @("--project-root", $ProjectRoot, "--task-root", $TaskRoot) -WorkingDirectory $ProjectRoot
    exit 0
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    Start-Process -FilePath "uv" -ArgumentList (@("run", "simple-ar-desktop", "--project-root", $ProjectRoot, "--task-root", $TaskRoot) + $(if ($Browser) { @("--browser") } else { @() })) -WorkingDirectory $RepoRoot -WindowStyle Hidden
    exit 0
}

throw "Unable to locate .venv or uv. Run `uv sync --locked --extra desktop` inside $RepoRoot first."
