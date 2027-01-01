# Find an installed Python 3.10+ (with tkinter) and create .venv for this app.
# Called by the launchers on first run. Kept ASCII-only for Windows PowerShell 5.1.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$venvDir = Join-Path $PSScriptRoot '.venv'
$venvPythonw = Join-Path $venvDir 'Scripts\pythonw.exe'
if (Test-Path -LiteralPath $venvPythonw) {
    Write-Host 'Python environment already exists.'
    exit 0
}

$candidates = New-Object System.Collections.ArrayList

function Add-Candidate {
    param(
        [string]$FilePath,
        [string[]]$PrefixArgs = @()
    )
    if ([string]::IsNullOrWhiteSpace($FilePath)) { return }
    [void]$script:candidates.Add([pscustomobject]@{
        File = $FilePath
        PrefixArgs = @($PrefixArgs)
    })
}

# 1) Python launcher (py.exe), if installed.
$py = Get-Command 'py.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($py) {
    Add-Candidate -FilePath $py.Source -PrefixArgs @('-3.12')
    Add-Candidate -FilePath $py.Source -PrefixArgs @('-3')
    Add-Candidate -FilePath $py.Source -PrefixArgs @()
}

# 2) python.exe on PATH. This includes the WindowsApps alias, which is rejected
#    by the probe below unless it is a real interpreter.
foreach ($name in @('python.exe', 'python3.exe', 'python3.12.exe')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) { Add-Candidate -FilePath $cmd.Source }
}

# 3) Common install locations, including the bundled DSH runtime on this machine.
$patterns = @(
    (Join-Path $env:USERPROFILE '.dsh\dsh-runtimes\*\dependencies\python\python.exe'),
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe')
)
if ($env:ProgramFiles) {
    $patterns += (Join-Path $env:ProgramFiles 'Python3*\python.exe')
}
$patterns += 'C:\Python3*\python.exe'

foreach ($pattern in $patterns) {
    foreach ($file in @(Get-ChildItem -Path $pattern -File -ErrorAction SilentlyContinue)) {
        Add-Candidate -FilePath $file.FullName
    }
}

function Test-Candidate {
    param($Candidate)
    try {
        $probeArgs = @($Candidate.PrefixArgs) + @(
            '-c',
            'import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
        )
        & $Candidate.File @probeArgs 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$selected = $null
foreach ($candidate in $candidates) {
    if (-not (Test-Path -LiteralPath $candidate.File -PathType Leaf)) { continue }
    if (Test-Candidate -Candidate $candidate) {
        $selected = $candidate
        break
    }
}

if ($null -eq $selected) {
    Write-Host ''
    Write-Host 'Could not find a working Python 3.10+ with tkinter.'
    Write-Host 'Install Python 3.12 from https://www.python.org/downloads/windows/'
    Write-Host 'and tick "Add python.exe to PATH", then run the launcher again.'
    Write-Host 'If Python is already installed, create the environment manually:'
    Write-Host '  & "C:\Path\to\python.exe" -m venv .venv'
    exit 1
}

$prefix = ($selected.PrefixArgs -join ' ')
Write-Host ("Found Python: {0} {1}" -f $selected.File, $prefix)
Write-Host 'Creating .venv (first run only)...'

$venvArgs = @($selected.PrefixArgs) + @('-m', 'venv', '--clear', $venvDir)
$venvExit = 1
try {
    & $selected.File @venvArgs
    $venvExit = $LASTEXITCODE
} catch {
    Write-Host ("Failed to start: {0}" -f $selected.File)
    Write-Host $_.Exception.Message
    exit 1
}

if ($venvExit -ne 0 -or -not (Test-Path -LiteralPath $venvPythonw)) {
    Write-Host ("Failed to create .venv using: {0} {1}" -f $selected.File, $prefix)
    exit 1
}

Write-Host 'Python environment is ready.'
exit 0
