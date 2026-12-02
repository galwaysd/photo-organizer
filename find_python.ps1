$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Add-Candidate([System.Collections.Generic.List[string]]$list, [string]$path) {
    if (-not [string]::IsNullOrWhiteSpace($path)) {
        $path = [Environment]::ExpandEnvironmentVariables($path.Trim([char[]]@([char]34, [char]32)))
        if (-not $list.Contains($path)) { [void]$list.Add($path) }
    }
}

function Resolve-Shortcut([string]$shortcutPath) {
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $target = [string]$shortcut.TargetPath
        if (-not $target) { return $null }
        $name = [System.IO.Path]::GetFileName($target).ToLowerInvariant()
        if ($name -eq 'pythonw.exe') {
            return (Join-Path (Split-Path -Parent $target) 'python.exe')
        }
        if ($name -eq 'pyw.exe') {
            return (Join-Path (Split-Path -Parent $target) 'py.exe')
        }
        if ($name -match '^python(3(\.\d+)?)?\.exe$') { return $target }
    } catch { }
    return $null
}

# Level 'full' : Python 3.9+ that can create a venv with pip (venv + ensurepip).
# Level 'basic': any standalone Python 3.9+ (bootstrap.py can then use uv if present).
function Test-Interpreter([string]$path, [string]$level = 'full') {
    if ([string]::IsNullOrWhiteSpace($path) -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        return $false
    }
    if ($path -match '(?i)\\venv\\|\\\.venv\\|\\hermes-agent\\') { return $false }
    if ($level -eq 'full') {
        $code = 'import sys,venv,ensurepip;print(sys.version_info.major,sys.version_info.minor,sys.prefix==sys.base_prefix)'
    } else {
        $code = 'import sys;print(sys.version_info.major,sys.version_info.minor,sys.prefix==sys.base_prefix)'
    }
    try {
        $status = & $path -c $code 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        $line = [string]($status | Select-Object -Last 1)
        if ($line -match '^3 (\d+) True$' -and [int]$Matches[1] -ge 9) { return $true }
    } catch { }
    return $false
}

function Get-Candidates {
    $candidates = [System.Collections.Generic.List[string]]::new()

    # Official Python launcher, if installed.
    $pyLauncher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($version in @('3.13','3.14','3.12','3.11','3.10','3')) {
            try {
                $found = & $pyLauncher.Source "-$version" -c 'import sys;print(sys.executable)' 2>$null
                if ($LASTEXITCODE -eq 0) { Add-Candidate $candidates ([string]($found | Select-Object -First 1)) }
            } catch { }
        }
    }

    # Installations from python.org and Python Install Manager.
    $roots = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python'),
        (Join-Path $env:LOCALAPPDATA 'Python'),
        (Join-Path $env:LOCALAPPDATA 'Programs'),
        $env:ProgramFiles,
        ${env:ProgramFiles(x86)},
        'C:\'
    )
    foreach ($base in $roots) {
        if ([string]::IsNullOrWhiteSpace($base)) { continue }
        foreach ($ver in @('313','314','312','311','310')) {
            Add-Candidate $candidates (Join-Path $base "Python$ver\python.exe")
            Add-Candidate $candidates (Join-Path $base "Python$ver-32\python.exe")
        }
    }
    foreach ($glob in @(
        (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.*\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe'),
        (Join-Path $env:USERPROFILE '.pyenv\pyenv-win\versions\3.*\python.exe')
    )) {
        foreach ($file in @(Get-Item -Path $glob -ErrorAction SilentlyContinue)) {
            if ($file -and $file.FullName) { Add-Candidate $candidates $file.FullName }
        }
    }

    # Windows Store Python aliases.
    foreach ($ver in @('3.13','3.14','3.12','3.11','3.10')) {
        Add-Candidate $candidates (Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\python$ver.exe")
    }

    # PEP 514: registry-based Python installs.
    foreach ($root in @('HKCU:\SOFTWARE\Python\PythonCore',
                        'HKLM:\SOFTWARE\Python\PythonCore',
                        'HKLM:\SOFTWARE\WOW6432Node\Python\PythonCore')) {
        foreach ($ver in @('3.13','3.14','3.12','3.11','3.10')) {
            try {
                $key = Get-Item "$root\$ver\InstallPath" -ErrorAction Stop
                Add-Candidate $candidates ([string]$key.GetValue('ExecutablePath'))
                $dir = [string]$key.GetValue('')
                if ($dir) { Add-Candidate $candidates (Join-Path $dir 'python.exe') }
            } catch { }
        }
    }

    # Resolve Start Menu "IDLE (Python 3.x)" shortcuts.
    $startMenus = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
        (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs')
    )
    foreach ($menu in $startMenus) {
        if (-not (Test-Path -LiteralPath $menu)) { continue }
        foreach ($link in @(Get-ChildItem -LiteralPath $menu -Filter '*IDLE*.lnk' -Recurse -File -ErrorAction SilentlyContinue)) {
            $target = Resolve-Shortcut $link.FullName
            if ($target) { Add-Candidate $candidates $target }
        }
    }

    # Interpreters found on PATH (never Hermes virtual environments).
    foreach ($name in @('python3.13.exe','python3.14.exe','python3.12.exe','python3.11.exe','python.exe')) {
        foreach ($cmd in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {
            if ($cmd.Source) { Add-Candidate $candidates ([string]$cmd.Source) }
        }
    }

    # uv-managed Pythons go LAST: they usually lack ensurepip, so they are only
    # useful together with uv itself (level 'tk').
    foreach ($file in @(Get-Item -Path (Join-Path $env:APPDATA 'uv\python\cpython-3.*\python.exe') -ErrorAction SilentlyContinue)) {
        if ($file -and $file.FullName) { Add-Candidate $candidates $file.FullName }
    }
    foreach ($file in @(Get-Item -Path (Join-Path $env:LOCALAPPDATA 'uv\python\cpython-3.*\python.exe') -ErrorAction SilentlyContinue)) {
        if ($file -and $file.FullName) { Add-Candidate $candidates $file.FullName }
    }
    return $candidates
}

function Find-Python([string]$level = 'full') {
    foreach ($candidate in (Get-Candidates)) {
        if (Test-Interpreter $candidate $level) { return $candidate }
    }
    return $null
}


$py = Find-Python 'full'
if (-not $py) { $py = Find-Python 'basic' }
if (-not $py) {
    Write-Host ''
    Write-Host 'No usable Python (3.9 or newer) was found on this computer.' -ForegroundColor Red
    Write-Host 'Please install Python from https://www.python.org/downloads/ ' -ForegroundColor Yellow
    Write-Host '(tick "Add python.exe to PATH" in the installer), then run this again.' -ForegroundColor Yellow
    exit 1
}
Write-Host "Using Python: $py"
& $py (Join-Path $here 'bootstrap.py')
exit $LASTEXITCODE
