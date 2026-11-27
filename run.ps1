#Requires -Version 5.1
<#
  CyberDeck bootstrap - the PowerShell half of the one-liner.

      irm https://raw.githubusercontent.com/ItzRza/CyberDeck/main/run.ps1 | iex

  Copyright (c) 2026 Rza (ItzRza) - All Rights Reserved.
  Proprietary source-available software. See LICENSE. Unauthorized copying,
  modification, or redistribution is strictly prohibited.

  What it does, in order:
    1. checks WSL1, offers to enable Microsoft-Windows-Subsystem-Linux
    2. shows the Kali / Ubuntu / Windows-host selector
    3. locates Python 3.10+ (py launcher, PATH, private copy, winget, python.org)
    4. creates %LOCALAPPDATA%\CyberDeck\.venv and installs textual/rich/psutil
    5. copies or downloads cyberdeck.py into %LOCALAPPDATA%\CyberDeck\app
    6. writes fast deck.cmd / cyber.cmd / cyberdeck.cmd shims
    7. registers deck/cyber functions in the PowerShell profile
    8. launches the TUI in this console with --distro <selection>

  Flags (when the script is run from disk):
    -Update        force a fresh copy of the app
    -NoLaunch      install only (skips the WSL menu)
    -NoRegister    do not touch WindowsApps, PATH or the PowerShell profile
    -NoWslSetup    skip WSL1 detection and the distro menu
    -Distro NAME   preselect kali, ubuntu, host or an exact distro name
    -SelectOnly    print the distro selection and exit (diagnostic)
    -SelfTest      run the headless UI smoke test through the installed venv
    -Uninstall     remove shims and the profile block
    -Purge         with -Uninstall, also delete app data and the venv

  When piped into iex there are no script arguments. Environment flags are
  accepted in that case:
    CYBERDECK_REPO, CYBERDECK_BRANCH, CYBERDECK_RAW_BASE
    CYBERDECK_DISTRO=kali|ubuntu|host|<exact name>
    CYBERDECK_NO_WSL_SETUP=1, CYBERDECK_NO_LAUNCH=1
    CYBERDECK_NO_REGISTER=1, CYBERDECK_UPDATE=1
    CYBERDECK_UNINSTALL=1, CYBERDECK_PURGE=1
    CYBERDECK_SELFTEST=1, CYBERDECK_SELECT_ONLY=1
#>

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch {
    # Older .NET builds may already negotiate TLS 1.2; continue.
}

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

$script:Repo = if ($env:CYBERDECK_REPO) { $env:CYBERDECK_REPO } else { 'ItzRza/CyberDeck' }
$script:Branch = if ($env:CYBERDECK_BRANCH) { $env:CYBERDECK_BRANCH } else { 'main' }
$script:RawBase = if ($env:CYBERDECK_RAW_BASE) {
    $env:CYBERDECK_RAW_BASE.TrimEnd('/')
} else {
    "https://raw.githubusercontent.com/$script:Repo/$script:Branch"
}

if (-not $env:LOCALAPPDATA) {
    $env:LOCALAPPDATA = [Environment]::GetFolderPath('LocalApplicationData')
}

$script:Root = Join-Path $env:LOCALAPPDATA 'CyberDeck'
$script:AppDir = Join-Path $script:Root 'app'
$script:VenvDir = Join-Path $script:Root '.venv'
$script:VenvPy = Join-Path $script:VenvDir 'Scripts\python.exe'
$script:BinDir = Join-Path $script:Root 'bin'
$script:WindowsApps = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
$script:AppPy = Join-Path $script:AppDir 'cyberdeck.py'
$script:ReqFile = Join-Path $script:AppDir 'requirements.txt'
$script:VersionFile = Join-Path $script:AppDir 'version.txt'
$script:DepsStamp = Join-Path $script:AppDir '.deps'
$script:Version = '0.0.0'

# --------------------------------------------------------------------------- #
# Argument parsing (no param block: this script is also executed by iex)
# --------------------------------------------------------------------------- #

$script:LaunchArgs = @()
$script:DoUpdate = $false
$script:DoLaunch = $true
$script:DoRegister = $true
$script:DoUninstall = $false
$script:DoPurge = $false
$script:DoSelfTest = $false
$script:NoWslSetup = $false
$script:DoSelectOnly = $false
$script:RequestedDistro = if ($env:CYBERDECK_DISTRO) { [string]$env:CYBERDECK_DISTRO } else { '' }
$script:SelectedDistro = ''
$script:WslReady = $false
$script:WslRebootRequired = $false

function Test-EnvFlag([string]$Name) {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if (-not $value) { return $false }
    return ($value -eq '1' -or $value -ieq 'true' -or $value -ieq 'yes')
}

if (Test-EnvFlag 'CYBERDECK_NO_LAUNCH') { $script:DoLaunch = $false }
if (Test-EnvFlag 'CYBERDECK_NO_REGISTER') { $script:DoRegister = $false }
if (Test-EnvFlag 'CYBERDECK_UPDATE') { $script:DoUpdate = $true }
if (Test-EnvFlag 'CYBERDECK_UNINSTALL') { $script:DoUninstall = $true }
if (Test-EnvFlag 'CYBERDECK_PURGE') { $script:DoPurge = $true }
if (Test-EnvFlag 'CYBERDECK_SELFTEST') { $script:DoSelfTest = $true }
if (Test-EnvFlag 'CYBERDECK_NO_WSL_SETUP') { $script:NoWslSetup = $true }
if (Test-EnvFlag 'CYBERDECK_SELECT_ONLY') { $script:DoSelectOnly = $true }

$argList = @($args)
for ($index = 0; $index -lt $argList.Count; $index++) {
    $argText = [string]$argList[$index]
    $consumed = $true
    switch -Regex ($argText) {
        '^-{1,2}update$' { $script:DoUpdate = $true }
        '^-{1,2}no-?launch$' { $script:DoLaunch = $false }
        '^-{1,2}no-?register$' { $script:DoRegister = $false }
        '^-{1,2}no-?wsl-?setup$' { $script:NoWslSetup = $true }
        '^-{1,2}select-?only$' { $script:DoSelectOnly = $true }
        '^-{1,2}uninstall$' { $script:DoUninstall = $true }
        '^-{1,2}purge$' { $script:DoPurge = $true }
        '^-{1,2}self-?test$' { $script:DoSelfTest = $true }
        '^-{1,2}host$' { $script:RequestedDistro = 'host' }
        '^-{1,2}distro=(.+)$' { $script:RequestedDistro = $Matches[1].Trim('"').Trim("'") }
        '^-{1,2}distro$' {
            if ($index + 1 -lt $argList.Count) {
                $index++
                $script:RequestedDistro = ([string]$argList[$index]).Trim('"').Trim("'")
            } else {
                Write-Host '  [!] -Distro requires a name' -ForegroundColor Yellow
            }
        }
        default { $consumed = $false }
    }
    if (-not $consumed) { $script:LaunchArgs += $argText }
}

# --------------------------------------------------------------------------- #
# Console helpers
# --------------------------------------------------------------------------- #

function Write-Ok([string]$Message) {
    Write-Host "  [+] $Message" -ForegroundColor Green
}

function Write-Step([string]$Message) {
    Write-Host "  [*] $Message" -ForegroundColor Cyan
}

function Write-Warn([string]$Message) {
    Write-Host "  [!] $Message" -ForegroundColor Yellow
}

function Write-Fail([string]$Message) {
    Write-Host "  [x] $Message" -ForegroundColor Red
}

function Restore-Console {
    try { [Console]::ResetColor() } catch { }
    try {
        [Console]::Out.Write(([char]27) + '[0m' + ([char]27) + '[?25h')
    } catch { }
}

function Show-Banner {
    Write-Host ""
    Write-Host "  +----------------------------------------------------+" -ForegroundColor DarkGreen
    Write-Host "  |  C Y B E R D E C K   //   terminal command center  |" -ForegroundColor Green
    Write-Host "  +----------------------------------------------------+" -ForegroundColor DarkGreen
    Write-Host ""
}

# --------------------------------------------------------------------------- #
# Download and app sync
# --------------------------------------------------------------------------- #

function Invoke-Download {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [Parameter(Mandatory = $true)][string]$Destination,
        [int]$Retries = 3
    )
    $parent = Split-Path -Parent $Destination
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $temp = $Destination + '.part'
    for ($attempt = 1; $attempt -le $Retries; $attempt++) {
        try {
            if (Test-Path -LiteralPath $temp) {
                Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
            }
            Invoke-WebRequest -Uri $Url -OutFile $temp -UseBasicParsing -TimeoutSec 35 `
                -Headers @{ 'User-Agent' = 'CyberDeck-Bootstrap/1.0'; 'Cache-Control' = 'no-cache' }
            if ((Get-Item -LiteralPath $temp).Length -le 0) { throw 'empty download' }
            Move-Item -LiteralPath $temp -Destination $Destination -Force
            return $true
        } catch {
            if ($attempt -eq $Retries) { return $false }
            Start-Sleep -Milliseconds (350 * $attempt)
        }
    }
    return $false
}

function Get-RemoteVersion {
    try {
        $url = "$script:RawBase/version.txt?ts=$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
        $response = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 8 `
            -Headers @{ 'User-Agent' = 'CyberDeck-Bootstrap/1.0'; 'Cache-Control' = 'no-cache' }
        $value = ([string]$response.Content).Trim()
        if ($response.Content -is [byte[]]) {
            $value = [Text.Encoding]::UTF8.GetString($response.Content).Trim()
        }
        if ($value -match '^\d+\.\d+\.\d+$') { return $value }
    } catch { }
    return ''
}

function Get-LocalVersion {
    if (Test-Path -LiteralPath $script:VersionFile) {
        try { return ((Get-Content -LiteralPath $script:VersionFile -Raw).Trim()) } catch { }
    }
    return ''
}

function Test-DeckFile([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    try {
        return [bool](Select-String -LiteralPath $Path -Pattern 'class CyberDeckApp' -Quiet)
    } catch {
        return $false
    }
}

function Get-SourceRoot {
    if ($PSScriptRoot) {
        $candidate = Join-Path $PSScriptRoot 'cyberdeck.py'
        if (Test-Path -LiteralPath $candidate) { return $PSScriptRoot }
    }
    return $null
}

function Sync-App {
    New-Item -ItemType Directory -Force -Path $script:AppDir | Out-Null

    $sourceRoot = Get-SourceRoot
    if ($sourceRoot) {
        Write-Step "using local repository files"
        Copy-Item -LiteralPath (Join-Path $sourceRoot 'cyberdeck.py') -Destination $script:AppPy -Force
        Copy-Item -LiteralPath (Join-Path $sourceRoot 'requirements.txt') -Destination $script:ReqFile -Force
        $sourceVersion = Join-Path $sourceRoot 'version.txt'
        if (Test-Path -LiteralPath $sourceVersion) {
            Copy-Item -LiteralPath $sourceVersion -Destination $script:VersionFile -Force
            $script:Version = Get-LocalVersion
        } else {
            $script:Version = 'dev'
            Set-Content -LiteralPath $script:VersionFile -Value 'dev' -Encoding ASCII
        }
        if (-not (Test-DeckFile $script:AppPy)) {
            throw "local cyberdeck.py looks invalid: $($script:AppPy)"
        }
        return
    }

    $remoteVersion = Get-RemoteVersion
    $localVersion = Get-LocalVersion
    $needSync = $script:DoUpdate -or (-not (Test-DeckFile $script:AppPy)) -or
        ($remoteVersion -and ($remoteVersion -ne $localVersion))

    if (-not $needSync) {
        $script:Version = if ($localVersion) { $localVersion } else { 'installed' }
        Write-Step "CyberDeck $($script:Version) is current"
        if (-not (Test-Path -LiteralPath $script:ReqFile)) {
            [void](Invoke-Download "$script:RawBase/requirements.txt" $script:ReqFile)
        }
        return
    }

    $label = if ($remoteVersion) { $remoteVersion } else { 'latest' }
    Write-Step "downloading CyberDeck $label from $script:Repo"
    $stamp = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
    $okApp = Invoke-Download "$script:RawBase/cyberdeck.py?ts=$stamp" $script:AppPy
    $okReq = Invoke-Download "$script:RawBase/requirements.txt?ts=$stamp" $script:ReqFile

    if (-not $okApp) {
        if (Test-DeckFile $script:AppPy) {
            Write-Warn "download failed; using the installed copy"
            $script:Version = if ($localVersion) { $localVersion } else { 'installed' }
            return
        }
        throw @"
Could not download cyberdeck.py.

  repo: $($script:Repo)
  url:  $script:RawBase/cyberdeck.py

Set CYBERDECK_REPO (and CYBERDECK_BRANCH if needed) to the fork you published:
  `$env:CYBERDECK_REPO = 'cyberdeck-cc/cyberdeck'
  irm https://raw.githubusercontent.com/`$env:CYBERDECK_REPO/main/run.ps1 | iex
"@
    }

    if (-not (Test-DeckFile $script:AppPy)) {
        Remove-Item -LiteralPath $script:AppPy -Force -ErrorAction SilentlyContinue
        throw "the downloaded cyberdeck.py is not a valid CyberDeck build"
    }
    if (-not $okReq -or -not (Test-Path -LiteralPath $script:ReqFile)) {
        throw "could not download requirements.txt from $script:RawBase"
    }

    $script:Version = if ($remoteVersion) { $remoteVersion } else { 'latest' }
    Set-Content -LiteralPath $script:VersionFile -Value $script:Version -Encoding ASCII
    Write-Ok "app synced to $($script:AppDir)"
}

# --------------------------------------------------------------------------- #
# Python discovery and installation
# --------------------------------------------------------------------------- #

function Get-PythonVersion([string]$Exe) {
    if (-not $Exe) { return $null }
    if (-not (Test-Path -LiteralPath $Exe)) { return $null }
    try {
        $output = & $Exe -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $line = @($output)[0]
        if ($line -notmatch '^(\d+)\.(\d+)$') { return $null }
        $major = [int]$Matches[1]
        $minor = [int]$Matches[2]
        if (($major -gt 3) -or (($major -eq 3) -and ($minor -ge 10))) {
            return "$major.$minor"
        }
    } catch {
        return $null
    }
    return $null
}

function Find-Python {
    $candidates = New-Object System.Collections.ArrayList

    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py -and $py.Source) {
        try {
            $candidate = (& $py.Source -3 -c "import sys;print(sys.executable)" 2>$null | Select-Object -First 1)
            if ($LASTEXITCODE -eq 0 -and $candidate -and (Test-Path -LiteralPath $candidate.Trim())) {
                [void]$candidates.Add($candidate.Trim())
            }
        } catch { }
    }

    foreach ($name in @('python', 'python3')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command -and $command.Source) {
            [void]$candidates.Add($command.Source)
        }
    }

    $private = Join-Path $script:Root 'python\python.exe'
    if (Test-Path -LiteralPath $private) { [void]$candidates.Add($private) }

    foreach ($pattern in @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe'),
        (Join-Path $env:ProgramFiles 'Python3*\python.exe'),
        'C:\Python3*\python.exe'
    )) {
        try {
            Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue |
                ForEach-Object { [void]$candidates.Add($_.FullName) }
        } catch { }
    }

    foreach ($exe in $candidates) {
        $version = Get-PythonVersion $exe
        if ($version) {
            return [pscustomobject]@{ Exe = $exe; Version = $version }
        }
    }
    return $null
}

function Install-Python {
    Write-Step "Python 3.10+ was not found; installing a private copy"

    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget -and $winget.Source) {
        Write-Step "trying winget (user scope)"
        try {
            & $winget.Source install --id Python.Python.3.12 -e --source winget `
                --scope user --silent --accept-package-agreements --accept-source-agreements
        } catch { }
        $found = Find-Python
        if ($found) {
            Write-Ok "Python $($found.Version) installed via winget"
            return $found
        }
    }

    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
    $version = '3.12.10'
    $url = "https://www.python.org/ftp/python/$version/python-$version-$arch.exe"
    $installer = Join-Path $env:TEMP "cyberdeck-python-$version-$arch.exe"
    Write-Step "downloading the official python.org installer"
    if (-not (Invoke-Download $url $installer)) {
        throw "could not download Python from python.org. Install Python 3.10+ manually and re-run."
    }

    $target = Join-Path $script:Root 'python'
    Write-Step "installing Python $version into $target"
    $argumentLine = '/quiet InstallAllUsers=0 PrependPath=0 Include_pip=1 Include_launcher=0 Include_test=0 TargetDir="' + $target + '"'
    $process = Start-Process -FilePath $installer -ArgumentList $argumentLine -Wait -PassThru
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue

    $privateExe = Join-Path $target 'python.exe'
    $privateVersion = Get-PythonVersion $privateExe
    if ($privateVersion) {
        Write-Ok "Python $privateVersion installed privately"
        return [pscustomobject]@{ Exe = $privateExe; Version = $privateVersion }
    }

    if ($process.ExitCode -ne 0) {
        throw "the Python installer exited with code $($process.ExitCode)"
    }
    throw "Python installation completed but python.exe was not found under $target"
}

# --------------------------------------------------------------------------- #
# Virtual environment
# --------------------------------------------------------------------------- #

function Ensure-Venv($Python) {
    if (Test-Path -LiteralPath $script:VenvPy) {
        & $script:VenvPy -c "import sys" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "the existing venv is broken; recreating it"
            Remove-Item -LiteralPath $script:VenvDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if (-not (Test-Path -LiteralPath $script:VenvPy)) {
        Write-Step "creating isolated venv at $($script:VenvDir)"
        & $Python.Exe -m venv $script:VenvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $script:VenvPy)) {
            throw "could not create the virtual environment (venv returned $LASTEXITCODE)"
        }
    }

    if (-not (Test-Path -LiteralPath $script:ReqFile)) {
        throw "requirements.txt is missing from $($script:AppDir)"
    }

    $hash = (Get-FileHash -LiteralPath $script:ReqFile -Algorithm SHA256).Hash
    $stamp = ''
    if (Test-Path -LiteralPath $script:DepsStamp) {
        try { $stamp = ((Get-Content -LiteralPath $script:DepsStamp -Raw).Trim()) } catch { }
    }

    $importsOk = $false
    if ($stamp -eq $hash) {
        & $script:VenvPy -c "import textual, psutil, rich" 2>$null
        $importsOk = ($LASTEXITCODE -eq 0)
    }

    if (-not $importsOk) {
        Write-Step "installing dependencies (textual, rich, psutil)"
        & $script:VenvPy -m pip install --disable-pip-version-check --no-input `
            --no-warn-script-location -r $script:ReqFile
        if ($LASTEXITCODE -ne 0) {
            throw "pip install failed with exit code $LASTEXITCODE"
        }
        & $script:VenvPy -c "import textual, psutil, rich" 2>$null
        if ($LASTEXITCODE -ne 0) {
            throw "dependency verification failed after pip install"
        }
        Set-Content -LiteralPath $script:DepsStamp -Value $hash -Encoding ASCII
        Write-Ok "dependencies installed"
    } else {
        Write-Step "dependency environment is current"
    }
}

# --------------------------------------------------------------------------- #
# Shims, PATH and PowerShell profile
# --------------------------------------------------------------------------- #

function New-ShimContent {
    $python = $script:VenvPy
    $app = $script:AppPy
    $bootstrap = "$script:RawBase/run.ps1"
    $lines = @(
        '@echo off',
        'setlocal',
        "if not exist `"$python`" (",
        '  echo CyberDeck is not installed. Re-run the bootstrap:',
        "  echo   irm $bootstrap ^| iex",
        '  exit /b 9009',
        ')',
        "`"$python`" -E -s `"$app`" %*",
        'exit /b %ERRORLEVEL%'
    )
    return (($lines -join "`r`n") + "`r`n")
}

function Write-Shims {
    New-Item -ItemType Directory -Force -Path $script:BinDir | Out-Null
    $content = New-ShimContent
    foreach ($name in @('deck', 'cyber', 'cyberdeck')) {
        Set-Content -LiteralPath (Join-Path $script:BinDir "$name.cmd") -Value $content -Encoding ASCII
    }

    if (-not $script:DoRegister) {
        Write-Ok "shims written to $($script:BinDir)"
        return
    }

    $installedToWindowsApps = $false
    if (Test-Path -LiteralPath $script:WindowsApps) {
        try {
            foreach ($name in @('deck', 'cyber', 'cyberdeck')) {
                Set-Content -LiteralPath (Join-Path $script:WindowsApps "$name.cmd") `
                    -Value $content -Encoding ASCII -ErrorAction Stop
            }
            $installedToWindowsApps = $true
            Write-Ok "shims registered in WindowsApps (on PATH)"
        } catch {
            Write-Warn "WindowsApps is not writable; using $($script:BinDir)"
        }
    }

    if (-not $installedToWindowsApps) {
        Add-UserPath $script:BinDir
    }
}

function Add-UserPath([string]$Directory) {
    $normalized = $Directory.TrimEnd('\')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = @()
    if ($userPath) { $parts = @($userPath -split ';' | Where-Object { $_.Trim() }) }
    $already = $parts | Where-Object { $_.TrimEnd('\') -ieq $normalized }
    if (-not $already) {
        $newPath = (@($parts) + $Directory) -join ';'
        [Environment]::SetEnvironmentVariable('Path', $newPath, 'User')
        Write-Ok "added $Directory to the user PATH"
    }
    $processParts = @($env:Path -split ';')
    $present = $processParts | Where-Object { $_.TrimEnd('\') -ieq $normalized }
    if (-not $present) { $env:Path = "$env:Path;$Directory" }
}

function Remove-UserPath([string]$Directory) {
    $normalized = $Directory.TrimEnd('\')
    try {
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if ($userPath) {
            $parts = @($userPath -split ';' | Where-Object { $_.Trim() -and ($_.TrimEnd('\') -ine $normalized) })
            [Environment]::SetEnvironmentVariable('Path', ($parts -join ';'), 'User')
        }
    } catch { }
}

function Register-Profile {
    if (-not $script:DoRegister) { return }

    $shimPath = (Join-Path $script:BinDir 'deck.cmd').Replace("'", "''")
    $block = @(
        '# >>> cyberdeck >>>',
        "function deck { & '$shimPath' @args }",
        'function cyber { deck @args }',
        '# <<< cyberdeck <<<'
    ) -join "`r`n"

    $profilePath = $env:CYBERDECK_PROFILE
    if (-not $profilePath) {
        try { $profilePath = $PROFILE.CurrentUserAllHosts } catch { }
    }
    if (-not $profilePath) {
        try { $profilePath = [string]$PROFILE } catch { }
    }
    if (-not $profilePath) {
        Write-Warn "could not resolve a PowerShell profile path; shims still work"
        return
    }

    try {
        $parent = Split-Path -Parent $profilePath
        if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
        $existing = ''
        if (Test-Path -LiteralPath $profilePath) {
            $existing = Get-Content -LiteralPath $profilePath -Raw -ErrorAction Stop
        }
        if ($existing -notmatch [regex]::Escape('# >>> cyberdeck >>>')) {
            Add-Content -LiteralPath $profilePath -Value ("`r`n" + $block + "`r`n") -Encoding UTF8
            Write-Ok "PowerShell profile updated (deck / cyber)"
        } else {
            Write-Step "PowerShell profile already has the deck function"
        }
    } catch {
        Write-Warn "could not update the PowerShell profile: $($_.Exception.Message)"
    }
}

function Remove-ProfileBlock {
    $profilePath = $env:CYBERDECK_PROFILE
    if (-not $profilePath) {
        try { $profilePath = $PROFILE.CurrentUserAllHosts } catch { }
    }
    if (-not $profilePath) {
        try { $profilePath = [string]$PROFILE } catch { }
    }
    if (-not $profilePath -or -not (Test-Path -LiteralPath $profilePath)) { return }

    try {
        $text = Get-Content -LiteralPath $profilePath -Raw -ErrorAction Stop
        if ($text -match [regex]::Escape('# >>> cyberdeck >>>')) {
            $pattern = '(?s)# >>> cyberdeck >>>.*?# <<< cyberdeck <<<\r?\n?'
            $text = [regex]::Replace($text, $pattern, '')
            Set-Content -LiteralPath $profilePath -Value $text -Encoding UTF8 -NoNewline
            Write-Ok "removed the deck functions from the PowerShell profile"
        }
    } catch {
        Write-Warn "could not clean the PowerShell profile: $($_.Exception.Message)"
    }
}

# --------------------------------------------------------------------------- #
# Uninstall
# --------------------------------------------------------------------------- #

function Uninstall-Deck {
    Write-Step "removing shims"
    foreach ($directory in @($script:BinDir, $script:WindowsApps)) {
        if (-not $directory -or -not (Test-Path -LiteralPath $directory)) { continue }
        foreach ($name in @('deck.cmd', 'cyber.cmd', 'cyberdeck.cmd')) {
            Remove-Item -LiteralPath (Join-Path $directory $name) -Force -ErrorAction SilentlyContinue
        }
    }
    Remove-ProfileBlock
    Remove-UserPath $script:BinDir

    if ($script:DoPurge) {
        Write-Step "deleting $($script:Root)"
        Remove-Item -LiteralPath $script:Root -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $script:Root) {
            Write-Warn "some files are still present (a process may be using the venv): $($script:Root)"
        } else {
            Write-Ok "CyberDeck removed"
        }
    } else {
        Write-Ok "shims removed; app data kept at $($script:Root) (use -Purge to delete)"
    }
}

# --------------------------------------------------------------------------- #
# WSL1 detection, setup, and the interactive distro selector
# --------------------------------------------------------------------------- #

function Test-IsAdmin {
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Test-IsInteractive {
    try { return (-not [Console]::IsInputRedirected) } catch { return $true }
}

function Get-WslExe {
    $command = Get-Command wsl -ErrorAction SilentlyContinue
    if ($command -and $command.Source) { return $command.Source }
    $candidate = Join-Path $env:SystemRoot 'System32\wsl.exe'
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    return $null
}

function Get-WslFeatureState {
    try {
        $feature = Get-WindowsOptionalFeature -Online -FeatureName 'Microsoft-Windows-Subsystem-Linux' -ErrorAction Stop
        if ($feature) { return [string]$feature.State }
    } catch { }
    $wslPath = Join-Path $env:SystemRoot 'System32\wsl.exe'
    $lxssPath = Join-Path $env:SystemRoot 'System32\lxss'
    if ((Test-Path -LiteralPath $wslPath) -and (Test-Path -LiteralPath $lxssPath)) {
        return 'Enabled'
    }
    return 'Unknown'
}

function Get-WslDistros {
    $wsl = Get-WslExe
    if (-not $wsl) { return @() }
    $previousUtf8 = $env:WSL_UTF8
    $env:WSL_UTF8 = '1'
    $result = @()
    try {
        $rawLines = @(& $wsl -l -v 2>$null)
        foreach ($raw in $rawLines) {
            $line = ([string]$raw).Replace("`0", '').Trim()
            if (-not $line) { continue }
            $isDefault = $line.StartsWith('*')
            if ($isDefault) { $line = $line.Substring(1).Trim() }
            $parts = @($line -split '\s+')
            if ($parts.Count -lt 3) { continue }
            $version = 0
            if (-not [int]::TryParse($parts[-1], [ref]$version)) { continue }
            $state = [string]$parts[-2]
            $name = (@($parts[0..($parts.Count - 3)]) -join ' ').Trim()
            if (-not $name) { continue }
            $result += [pscustomobject]@{
                Name = $name
                State = $state
                Version = $version
                Default = $isDefault
            }
        }
        if ($result.Count -eq 0) {
            foreach ($raw in @(& $wsl -l -q 2>$null)) {
                $name = ([string]$raw).Replace("`0", '').Trim().TrimStart('*').Trim()
                if ($name) {
                    $result += [pscustomobject]@{
                        Name = $name
                        State = 'Unknown'
                        Version = 0
                        Default = $false
                    }
                }
            }
        }
    } catch { }
    finally {
        if ($null -eq $previousUtf8) {
            Remove-Item Env:WSL_UTF8 -ErrorAction SilentlyContinue
        } else {
            $env:WSL_UTF8 = $previousUtf8
        }
    }
    return @($result)
}

function Find-Distro {
    param([array]$Distros = @(), [string]$Kind)
    foreach ($distro in @($Distros)) {
        if ($Kind -eq 'kali' -and $distro.Name -match '(?i)kali') { return $distro }
        if ($Kind -eq 'ubuntu' -and $distro.Name -match '(?i)ubuntu') { return $distro }
    }
    return $null
}

function Resolve-RequestedDistro {
    param([string]$Request, [array]$Distros = @())
    $value = ([string]$Request).Trim()
    if (-not $value) { return $null }
    if ($value -match '^(?i)(host|windows|win)$') { return 'host' }
    if ($value -match '^(?i)kali$') {
        $distro = Find-Distro $Distros 'kali'
        if ($distro) { return $distro.Name }
        return $null
    }
    if ($value -match '^(?i)ubuntu$') {
        $distro = Find-Distro $Distros 'ubuntu'
        if ($distro) { return $distro.Name }
        return $null
    }
    foreach ($distro in @($Distros)) {
        if ($distro.Name -ieq $value) { return $distro.Name }
    }
    foreach ($distro in @($Distros)) {
        if ($distro.Name -like "$value*") { return $distro.Name }
    }
    return $null
}

function Confirm-YesNo {
    param([string]$Prompt)
    if (-not (Test-IsInteractive)) { return $false }
    $answer = Read-Host $Prompt
    return [bool](([string]$answer).Trim() -match '^(?i)y(es)?$')
}

function Invoke-AdminScript {
    param(
        [Parameter(Mandatory = $true)][string]$Script,
        [string]$Label = 'administrator task'
    )
    $temp = Join-Path $env:TEMP ('cyberdeck-admin-' + [guid]::NewGuid().ToString('N') + '.ps1')
    $log = $temp + '.log'
    $template = @'
$ErrorActionPreference = 'Stop'
try {
__SCRIPT__
  exit $LASTEXITCODE
} catch {
  ($_ | Out-String) | Set-Content -LiteralPath '__LOG__' -Encoding UTF8
  exit 1
}
'@
    $body = $template.Replace('__SCRIPT__', $Script).Replace('__LOG__', $log.Replace("'", "''"))
    Set-Content -LiteralPath $temp -Value $body -Encoding UTF8
    Write-Step "$Label (administrator)"
    $argumentLine = '-NoProfile -ExecutionPolicy Bypass -File "' + $temp + '"'
    $code = 0
    try {
        if (Test-IsAdmin) {
            $process = Start-Process -FilePath 'powershell.exe' -ArgumentList $argumentLine -NoNewWindow -Wait -PassThru
        } else {
            Write-Step 'requesting elevation (UAC)'
            $process = Start-Process -FilePath 'powershell.exe' -ArgumentList $argumentLine -Verb RunAs -Wait -PassThru
        }
        if ($process) { $code = [int]$process.ExitCode }
    } catch {
        Write-Warn "elevation was cancelled or failed: $($_.Exception.Message)"
        $code = 1223
    } finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $log) {
        Get-Content -LiteralPath $log | ForEach-Object { Write-Host "      $_" -ForegroundColor DarkGray }
        Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue
    }
    return $code
}

function Enable-Wsl1 {
    if ($script:WslReady) { return $true }
    $script = @'
& "$env:SystemRoot\System32\dism.exe" /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
$code = $LASTEXITCODE
if ($code -eq 3010) { exit 3010 }
if ($code -ne 0) { exit $code }
if (-not (Test-Path "$env:SystemRoot\System32\wsl.exe")) { exit 2 }
& "$env:SystemRoot\System32\wsl.exe" --set-default-version 1
exit $LASTEXITCODE
'@
    $code = Invoke-AdminScript -Script $script -Label 'enabling Microsoft-Windows-Subsystem-Linux'
    if ($code -eq 3010) {
        $script:WslRebootRequired = $true
        Write-Warn 'WSL1 was enabled, but Windows requires a reboot before a distro can be installed.'
        Write-Host '      Reboot, then run the one-liner again to install Kali or Ubuntu.' -ForegroundColor DarkGray
        return $false
    }
    if ($code -eq 1223) {
        Write-Warn 'WSL1 setup was not completed because elevation was cancelled.'
        return $false
    }
    if ($code -ne 0) {
        Write-Warn "WSL1 setup failed with exit code $code."
        return $false
    }
    if (-not (Get-WslExe)) {
        $script:WslRebootRequired = $true
        Write-Warn 'wsl.exe is still missing; a reboot is required before a distro can be installed.'
        return $false
    }
    $script:WslReady = $true
    Write-Ok 'WSL1 is enabled and wsl --set-default-version 1 was applied'
    return $true
}

function Ensure-WslReady {
    if ($script:WslReady) { return $true }
    if ($script:WslRebootRequired) {
        Write-Warn 'WSL1 is enabled but Windows must reboot before distros can be installed.'
        return $false
    }
    if (-not (Test-IsInteractive)) { return $false }
    $feature = Get-WslFeatureState
    if ($feature -eq 'Enabled' -and (Get-WslExe)) {
        $script:WslReady = $true
        return $true
    }
    $answer = Confirm-YesNo 'WSL1 is not installed. Would you like to enable WSL1 and install a Linux security distro now? (Y/N)'
    if (-not $answer) {
        Write-Host '  [!] Continuing without WSL1. Windows host mode remains available.' -ForegroundColor Yellow
        return $false
    }
    return (Enable-Wsl1)
}

function Convert-DistroToWsl1 {
    param([string]$Name)
    $wsl = Get-WslExe
    if (-not $wsl) { return $false }
    $distro = Get-WslDistros | Where-Object { $_.Name -ieq $Name } | Select-Object -First 1
    if ($distro -and $distro.Version -eq 1) { return $true }
    Write-Step "converting $Name to WSL1 (this can take several minutes)"
    $script = "& '$wsl' --terminate '$Name'`r`n" +
        "& '$wsl' --set-version '$Name' 1`r`n" +
        "exit `$LASTEXITCODE"
    $code = Invoke-AdminScript -Script $script -Label "converting $Name to WSL1"
    if ($code -ne 0) {
        Write-Warn "WSL1 conversion failed with code $code."
        Write-Host "      Manual: wsl --set-version $Name 1" -ForegroundColor DarkGray
        return $false
    }
    $distro = Get-WslDistros | Where-Object { $_.Name -ieq $Name } | Select-Object -First 1
    if ($distro -and $distro.Version -eq 1) {
        Write-Ok "$Name is running as WSL1"
        return $true
    }
    Write-Warn "$Name did not report WSL1 after conversion; it will still be usable."
    return $false
}

function Install-WslDistro {
    param([string]$InstallName, [string]$Kind)
    if (-not (Ensure-WslReady)) {
        Write-Warn "WSL1 is not ready; cannot install $InstallName automatically."
        return $null
    }
    if ($script:WslRebootRequired) { return $null }
    $wsl = Get-WslExe
    if (-not $wsl) {
        Write-Warn 'wsl.exe is not available.'
        return $null
    }

    $script = "& '$wsl' --install -d '$InstallName' --no-launch`r`n" +
        "if (`$LASTEXITCODE -ne 0) { exit `$LASTEXITCODE }`r`n" +
        "& '$wsl' --set-default-version 1`r`n" +
        "exit `$LASTEXITCODE"
    $code = Invoke-AdminScript -Script $script -Label "installing $InstallName"
    if ($code -ne 0) {
        Write-Warn "Automatic install of $InstallName failed with code $code."
        Write-Host "      Manual: wsl --install -d $InstallName --no-launch" -ForegroundColor DarkGray
        Write-Host "              wsl --set-version $InstallName 1" -ForegroundColor DarkGray
        return $null
    }

    $distro = $null
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        $distro = Find-Distro (Get-WslDistros) $Kind
        if ($distro) { break }
        Start-Sleep -Seconds 2
    }
    if (-not $distro) {
        Write-Warn "$InstallName was not registered after installation."
        return $null
    }

    try { & $wsl -d $distro.Name -u root -e true 2>$null | Out-Null } catch { }
    if ($distro.Version -ne 1) {
        [void](Convert-DistroToWsl1 $distro.Name)
    }
    $distro = Find-Distro (Get-WslDistros) $Kind
    if ($distro) { return $distro.Name }
    return $InstallName
}

function Confirm-Wsl1 {
    param($Distro, [string]$Title)
    if ($Distro.Version -eq 1) {
        Write-Ok "$Title is ready on WSL1 ($($Distro.Name))"
        return $Distro.Name
    }
    if ($Distro.Version -eq 2) {
        $convert = Confirm-YesNo "$Title is installed on WSL2. Convert it to WSL1 now? (Y/N)"
        if ($convert) { [void](Convert-DistroToWsl1 $Distro.Name) }
    }
    return $Distro.Name
}

function Select-OrInstall {
    param([string]$Kind, [string]$Title, [string]$InstallName)
    $distro = Find-Distro (Get-WslDistros) $Kind
    if ($distro) { return (Confirm-Wsl1 $distro $Title) }

    if (-not (Ensure-WslReady)) {
        Write-Warn "WSL1 is not ready; cannot install $Title."
        return $null
    }
    if ($script:WslRebootRequired) { return $null }
    if (-not (Confirm-YesNo "$Title is not installed. Install it now? (Y/N)")) {
        return $null
    }
    $name = Install-WslDistro $InstallName $Kind
    if (-not $name) { return $null }
    $distro = Find-Distro (Get-WslDistros) $Kind
    if ($distro) { return (Confirm-Wsl1 $distro $Title) }
    return $name
}

function Write-DistroOption {
    param([string]$Number, [string]$Title, $Distro)
    Write-Host "   [$Number] " -NoNewline -ForegroundColor Cyan
    Write-Host $Title -NoNewline -ForegroundColor Green
    if ($Distro) {
        $version = if ($Distro.Version) { "WSL$($Distro.Version)" } else { 'WSL?' }
        $color = if ($Distro.Version -eq 1) { 'Green' } else { 'Yellow' }
        Write-Host "   $($Distro.Name) | $version | $($Distro.State)" -ForegroundColor $color
    } else {
        Write-Host '   not installed' -ForegroundColor Yellow
    }
}

function Select-DistroMenu {
    if ($script:RequestedDistro) {
        $distros = @(Get-WslDistros)
        $resolved = Resolve-RequestedDistro $script:RequestedDistro $distros
        if ($resolved) {
            Write-Ok "selected environment: $resolved"
            return $resolved
        }
        Write-Warn "requested environment '$($script:RequestedDistro)' is not available; using Windows host."
        return 'host'
    }
    if ($script:NoWslSetup -or -not (Test-IsInteractive)) {
        return 'host'
    }

    [void](Ensure-WslReady)

    while ($true) {
        $distros = @(Get-WslDistros)
        $kali = Find-Distro $distros 'kali'
        $ubuntu = Find-Distro $distros 'ubuntu'

        Write-Host ''
        Write-Host '  +--------------------------------------------------------------+' -ForegroundColor DarkCyan
        Write-Host '  |  SELECT ENVIRONMENT                                          |' -ForegroundColor Cyan
        Write-Host '  +--------------------------------------------------------------+' -ForegroundColor DarkCyan
        Write-DistroOption '1' 'Kali Linux (WSL1)' $kali
        Write-DistroOption '2' 'Ubuntu (WSL1)' $ubuntu
        Write-Host '   [3] ' -NoNewline -ForegroundColor Cyan
        Write-Host 'Windows Native Host Only' -NoNewline -ForegroundColor Green
        Write-Host '   no WSL required' -ForegroundColor DarkGray
        if ($script:WslRebootRequired) {
            Write-Host '  [!] Reboot required before new distros can be installed.' -ForegroundColor Yellow
        }
        Write-Host ''

        $choice = ([string](Read-Host '  Select an environment [1-3]')).Trim()
        if ($choice -eq '3') {
            Write-Ok 'selected environment: host'
            return 'host'
        }
        if ($choice -eq '1' -or $choice -eq '2') {
            if ($choice -eq '1') {
                $name = Select-OrInstall 'kali' 'Kali Linux' 'kali-linux'
            } else {
                $name = Select-OrInstall 'ubuntu' 'Ubuntu' 'Ubuntu'
            }
            if ($name) {
                Write-Ok "selected environment: $name"
                return $name
            }
            Write-Warn 'No distro selected; returning to the menu.'
            continue
        }
        Write-Warn 'Enter 1, 2 or 3.'
    }
}

# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

Show-Banner

try {
    if ($script:DoUninstall) {
        Uninstall-Deck
        return
    }

    $script:SelectedDistro = 'host'
    if ($script:DoSelectOnly) {
        $script:SelectedDistro = Select-DistroMenu
        Write-Ok "selection: $($script:SelectedDistro)"
        return
    }
    if ($script:DoLaunch -and -not $script:DoSelfTest) {
        $script:SelectedDistro = Select-DistroMenu
        if (-not $script:SelectedDistro) { $script:SelectedDistro = 'host' }
    }

    Write-Step "preparing $($script:Root)"
    New-Item -ItemType Directory -Force -Path $script:Root | Out-Null
    Sync-App

    $python = Find-Python
    if (-not $python) {
        $python = Install-Python
    }
    if (-not $python) {
        throw "Python 3.10+ is required. Install it from https://www.python.org/downloads/windows/ and re-run."
    }
    Write-Step "using Python $($python.Version) at $($python.Exe)"

    Ensure-Venv $python
    Write-Shims
    Register-Profile

    if ($script:DoSelfTest) {
        Write-Step "running the headless self-test"
        & $script:VenvPy -E -s $script:AppPy --selftest
        $testCode = $LASTEXITCODE
        if ($testCode -eq 0) {
            Write-Ok "self-test passed"
        } else {
            Write-Fail "self-test failed with code $testCode"
        }
        return
    }

    if (-not $script:DoLaunch) {
        Write-Ok "CyberDeck $($script:Version) is installed"
        Write-Host "      app   $($script:AppPy)" -ForegroundColor DarkGray
        Write-Host "      venv  $($script:VenvDir)" -ForegroundColor DarkGray
        Write-Host "      shim  $(Join-Path $script:BinDir 'deck.cmd')" -ForegroundColor DarkGray
        Write-Host "      run   deck --doctor" -ForegroundColor DarkGray
        return
    }

    Write-Step "launching CyberDeck $($script:Version)"
    $argv = @('-E', '-s', $script:AppPy) + $script:LaunchArgs
    if ($script:SelectedDistro) {
        $argv += @('--distro', $script:SelectedDistro)
    }
    & $script:VenvPy @argv
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        Write-Warn "CyberDeck exited with code $exitCode"
    }
} catch {
    Write-Fail $_.Exception.Message
    if (Test-EnvFlag 'CYBERDECK_DEBUG') {
        if ($_.ScriptStackTrace) {
            Write-Host $_.ScriptStackTrace -ForegroundColor DarkGray
        }
    } else {
        Write-Host "      set CYBERDECK_DEBUG=1 for a stack trace" -ForegroundColor DarkGray
    }
} finally {
    Restore-Console
}
