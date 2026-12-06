# Install or uninstall the `env-sync` CLI wrappers into %USERPROFILE%\.local\bin.
#
#   .\install.ps1              install env-sync.cmd and Git Bash shim + add to User PATH
#   .\install.ps1 -DryRun      show what would happen without modifying files or PATH
#   .\install.ps1 -Uninstall   remove the shims created by this script
#   .\install.ps1 -Help        show this help message
param(
    [switch]$DryRun,
    [switch]$Uninstall,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Write-Output "Usage: .\install.ps1 [-DryRun] [-Uninstall] [-Help]"
    Write-Output "Installs env-sync wrappers into $HOME\.local\bin and adds it to User PATH."
    exit 0
}

$Repo = $PSScriptRoot
$BinDir = Join-Path (Join-Path $HOME ".local") "bin"
$CmdShim = Join-Path $BinDir "env-sync.cmd"
$ShShim = Join-Path $BinDir "env-sync"
$Marker = "managed-by: env-sync-install"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Test-HasMarker {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $text = [System.IO.File]::ReadAllText($Path)
    return $text.Contains($Marker)
}

function Write-Shim {
    param([string]$Path, [string]$Content)
    if ((Test-Path -LiteralPath $Path) -and -not (Test-HasMarker $Path)) {
        Write-Output "  skip $Path (exists and is not managed by env-sync)"
        return
    }
    if ($DryRun) {
        Write-Output "  would: write $Path"
        return
    }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Path) | Out-Null
    [System.IO.File]::WriteAllText($Path, $Content, $Utf8NoBom)
    Write-Output "  installed $Path"
}

function Remove-ManagedShim {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return
    }
    if (Test-HasMarker $Path) {
        if ($DryRun) {
            Write-Output "  would: remove $Path"
        } else {
            Remove-Item -LiteralPath $Path -Force
            Write-Output "  removed $Path"
        }
    } else {
        Write-Output "  skip $Path (not managed by env-sync)"
    }
}

Write-Output "cli:"
if ($Uninstall) {
    Remove-ManagedShim $CmdShim
    Remove-ManagedShim $ShShim
    exit 0
}

$RepoCmd = Join-Path (Join-Path $Repo "bin") "env-sync.cmd"
$RepoSh = (($Repo -replace "\\", "/") + "/bin/env-sync")

$CmdContent = "@echo off`r`nREM $Marker`r`ncall `"$RepoCmd`" %*`r`nexit /b %ERRORLEVEL%`r`n"
$ShContent = "#!/usr/bin/env sh`n# $Marker`nif command -v python3 >/dev/null 2>&1; then`n  exec python3 `"$RepoSh`" `"`$@`"`nelif command -v python >/dev/null 2>&1; then`n  exec python `"$RepoSh`" `"`$@`"`nelse`n  exec py -3 `"$RepoSh`" `"`$@`"`nfi`n"

Write-Shim $CmdShim $CmdContent
Write-Shim $ShShim $ShContent

# Add %USERPROFILE%\.local\bin to User PATH if missing
$NormalizedBin = [System.IO.Path]::GetFullPath($BinDir).TrimEnd("\")
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($null -eq $UserPath) { $UserPath = "" }
$Parts = $UserPath -split ";" | Where-Object { $_ -and $_.Trim() -ne "" }
$AlreadyInUserPath = $false
foreach ($p in $Parts) {
    $normP = $p.Trim().TrimEnd("\")
    if ($normP.Equals($NormalizedBin, [System.StringComparison]::OrdinalIgnoreCase)) {
        $AlreadyInUserPath = $true
        break
    }
}

if (-not $AlreadyInUserPath) {
    if ($DryRun) {
        Write-Output "  would: add $NormalizedBin to User PATH"
    } else {
        $NewParts = @($Parts) + @($NormalizedBin)
        $NewUserPath = $NewParts -join ";"
        [Environment]::SetEnvironmentVariable("Path", $NewUserPath, "User")
        if (-not (($env:Path -split ";") -contains $NormalizedBin)) {
            $env:Path = "$env:Path;$NormalizedBin"
        }
        Write-Output "  added $NormalizedBin to User PATH (restart new terminals if needed)"
    }
} else {
    Write-Output "  PATH already contains $NormalizedBin"
}

# Verify Python 3.9+ availability
$PyOk = $false
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
    try {
        if ($cand.Count -eq 2) {
            & $cand[0] $cand[1] -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" *> $null
        } else {
            & $cand[0] -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" *> $null
        }
        if ($LASTEXITCODE -eq 0) {
            $PyOk = $true
            break
        }
    } catch {
    }
}
if (-not $PyOk) {
    Write-Output "  note: Python 3.9+ was not detected; install Python 3.9+ from python.org or winget install Python.Python.3.12"
}
