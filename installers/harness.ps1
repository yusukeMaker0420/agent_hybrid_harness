#Requires -Version 5.1
<#
.SYNOPSIS
    guarded-ai-dev-harness Windows PowerShell wrapper
.DESCRIPTION
    Invokes project-local .venv\Scripts\guarded-harness.exe (or guarded-harness on PATH)
    and propagates its exact exit code.
#>
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$LocalBin = Join-Path $RepoRoot ".venv\Scripts\guarded-harness.exe"

if (Test-Path $LocalBin) {
    $Exe = $LocalBin
} else {
    $Cmd = Get-Command guarded-harness -ErrorAction SilentlyContinue
    if ($null -ne $Cmd) {
        $Exe = $Cmd.Source
    } else {
        Write-Error "guarded-harness not found. Install with: pip install guarded-ai-dev-harness"
        exit 2
    }
}

& $Exe @args
exit $LASTEXITCODE
