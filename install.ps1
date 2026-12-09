#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Yes,
    [switch]$SkillLink,
    [switch]$Venv,
    [switch]$NoPip,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Help) {
    @"
Usage: .\install.ps1 [-Yes] [-SkillLink] [-Venv] [-NoPip] [-Help]

Options:
  -Yes        Non-interactive mode (accept defaults without prompting)
  -SkillLink  Create an NTFS junction at %USERPROFILE%\.claude\skills\claudeberg
  -Venv       Install into a local .venv inside the repository
  -NoPip      Skip pip install -e . and create .cmd shims in %LOCALAPPDATA%\claudeberg\bin
  -Help       Show this help message
"@ | Write-Host
    exit 0
}

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Find-Python310 {
    $candidates = @(
        @{ Cmd = "py"; Args = @("-3") },
        @{ Cmd = "python"; Args = @() },
        @{ Cmd = "python3"; Args = @() }
    )
    foreach ($cand in $candidates) {
        $found = Get-Command $cand.Cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        try {
            $verOut = & $cand.Cmd @($cand.Args + @("-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')")) 2>$null
            if ($LASTEXITCODE -eq 0 -and $verOut) {
                $parts = $verOut.Trim().Split(".")
                if ([int]$parts[0] -gt 3 -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 10)) {
                    return $cand
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

$Py = Find-Python310
if (-not $Py) {
    Write-Error "Python >= 3.10 is required (via py -3 or python) but was not found in PATH."
    exit 1
}

$PyVer = & $Py.Cmd @($Py.Args + @("--version")) 2>&1
Write-Host "[ok] $PyVer"

# Optional venv or user install
$PyExec = $Py.Cmd
$PyExecArgs = $Py.Args
$ScriptsDir = $null

if ($Venv) {
    $VenvDir = Join-Path $RootDir ".venv"
    if (-not (Test-Path $VenvDir)) {
        Write-Host "[setup] Creating virtual environment at $VenvDir"
        & $Py.Cmd @($Py.Args + @("-m", "venv", $VenvDir))
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    $PyExec = Join-Path $VenvDir "Scripts\python.exe"
    $PyExecArgs = @()
    $ScriptsDir = Join-Path $VenvDir "Scripts"
}

if (-not $NoPip) {
    $pipArgs = @("-m", "pip", "install", "--no-build-isolation", "--no-deps")
    if (-not $Venv) {
        $pipArgs += "--user"
    }
    $pipArgs += @("-e", $RootDir)
    try {
        & $PyExec @($PyExecArgs + $pipArgs)
        if ($LASTEXITCODE -eq 0) {
            if (-not $ScriptsDir) {
                $userBase = & $PyExec @($PyExecArgs + @("-c", "import site, os; print(os.path.join(site.USER_BASE, 'Scripts'))")) 2>$null
                if ($LASTEXITCODE -eq 0 -and $userBase) {
                    $ScriptsDir = $userBase.Trim()
                }
            }
            Write-Host "[ok] Installed claudeberg in editable mode"
        } else {
            Write-Warning "pip install -e . failed; falling back to .cmd shims."
            $NoPip = $true
        }
    } catch {
        Write-Warning "pip install -e . failed; falling back to .cmd shims."
        $NoPip = $true
    }
}

if ($NoPip) {
    $ShimDir = Join-Path $env:LOCALAPPDATA "claudeberg\bin"
    New-Item -ItemType Directory -Force -Path $ShimDir | Out-Null
    $ScriptsDir = $ShimDir
    foreach ($cmd in @("regista", "worker", "operaio-agy", "qwen-locale", "regista-promemoria")) {
        $srcCmd = Join-Path $RootDir "bin\$cmd.cmd"
        $dstCmd = Join-Path $ShimDir "$cmd.cmd"
        if (Test-Path $srcCmd) {
            Copy-Item -Force $srcCmd $dstCmd
        }
    }
    Write-Host "[ok] Created .cmd shims in $ShimDir"
}

# Initialize config.json if missing (never overwrite)
$ConfigPath = Join-Path $RootDir "config.json"
$ExamplePath = Join-Path $RootDir "config.example.json"
if (Test-Path $ConfigPath) {
    Write-Host "[ok] config.json already exists (untouched)"
} elseif (Test-Path $ExamplePath) {
    $runInit = $false
    if (-not $Yes) {
        $ans = Read-Host "config.json missing. Run 'regista init' wizard? [y/N]"
        if ($ans -match '^(y|yes)$') { $runInit = $true }
    }
    if ($runInit) {
        & $PyExec @($PyExecArgs + @((Join-Path $RootDir "scripts\regista.py"), "init"))
    } else {
        Copy-Item $ExamplePath $ConfigPath
        Write-Host "[created] config.json from config.example.json"
    }
} else {
    Write-Warning "config.example.json not found; skipping config.json creation"
}

# Add ScriptsDir to User PATH if needed
if ($ScriptsDir -and (Test-Path $ScriptsDir)) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $pathParts = @()
    if ($userPath) { $pathParts = $userPath.Split(";") | Where-Object { $_ -ne "" } }
    if ($pathParts -notcontains $ScriptsDir) {
        $addPath = $Yes
        if (-not $Yes) {
            $ans = Read-Host "Add $ScriptsDir to User PATH? [Y/n]"
            $addPath = ($ans -eq "" -or $ans -match '^(y|yes)$')
        }
        if ($addPath) {
            $newPath = if ($userPath) { "$userPath;$ScriptsDir" } else { $ScriptsDir }
            [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
            $env:Path = "$env:Path;$ScriptsDir"
            Write-Host "[ok] Added $ScriptsDir to User PATH"
        }
    } else {
        Write-Host "[ok] $ScriptsDir already in User PATH"
    }
}

# Optional SkillLink via NTFS Junction (no admin required)
if ($SkillLink) {
    $SkillParent = Join-Path $env:USERPROFILE ".claude\skills"
    $SkillTarget = Join-Path $SkillParent "claudeberg"
    New-Item -ItemType Directory -Force -Path $SkillParent | Out-Null
    if (Test-Path $SkillTarget) {
        $item = Get-Item $SkillTarget -Force
        if ($item.LinkType -eq "Junction" -and $item.Target -contains $RootDir) {
            Write-Host "[ok] Skill junction already points to $RootDir"
        } else {
            $replace = $Yes
            if (-not $Yes) {
                $ans = Read-Host "Destination $SkillTarget already exists. Replace? [y/N]"
                $replace = ($ans -match '^(y|yes)$')
            }
            if ($replace) {
                Remove-Item -Recurse -Force $SkillTarget
                New-Item -ItemType Junction -Path $SkillTarget -Target $RootDir | Out-Null
                Write-Host "[linked] $SkillTarget -> $RootDir"
            } else {
                Write-Host "[skip] $SkillTarget"
            }
        }
    } else {
        New-Item -ItemType Junction -Path $SkillTarget -Target $RootDir | Out-Null
        Write-Host "[linked] $SkillTarget -> $RootDir"
    }
}

Write-Host ""
Write-Host "Installation complete. Next steps:"
Write-Host "  regista status"
Write-Host "  regista route --demo --category codice --difficulty media"
Write-Host "  regista init    # interactive configuration wizard"
Write-Host "  regista setup   # configure hooks and integrations"
