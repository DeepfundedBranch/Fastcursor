<#
.SYNOPSIS
Installs or updates fastcursor for the current user. No administrator rights are needed or wanted.
.EXAMPLE
.\install.ps1 -Vault "D:\Obsidian\Main\fastcursor" -Autostart
#>
param(
    [string]$Dir = "",            # normally D:\fastcursor, or fastcursor in the user folder on a PC without a hard disk D:
    [string]$Vault = "",          # folder inside the Obsidian vault for the route files
    [switch]$Autostart,           # start with Windows, in the tray
    [switch]$NoVoice,             # without the speech model for voice commands (650 MB)
    [switch]$NoDoctor,
    [switch]$AllowElevated        # only for the automatic tests
)
$ErrorActionPreference = "Stop"
trap { Write-Host "$_" -ForegroundColor Red; exit 1 }

# The next two functions run programs. With "Stop", Windows PowerShell 5.1 can end the script at the first
# line that a program writes to stderr, also when it is only a warning. So the exit code decides.

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    $ErrorActionPreference = "Continue"
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed with exit code $LASTEXITCODE. See the lines above." }
}

# True when the command starts a Python that fits. The placeholder of the Microsoft Store does not.
function Test-Python([string[]]$Command, [string]$Modules) {
    $ErrorActionPreference = "Continue"
    $program = $Command[0]
    $options = @($Command | Select-Object -Skip 1)
    $code = "import sys, $Modules; sys.exit(sys.version_info < (3, 12) or sys.maxsize < 2**32)"
    try { & $program @options -c $code 2>$null | Out-Null } catch { return $false }
    return $LASTEXITCODE -eq 0
}

# Also for relative paths and for the quote that stays at the end of "D:\My Vault\" on a command line.
function Get-FullPath([string]$Path) {
    $Path = $Path.TrimEnd('"')
    $drive = [IO.Path]::GetPathRoot($Path)
    if ($drive -and -not (Test-Path -LiteralPath $drive)) {
        throw "There is no drive $drive for $Path. Choose another folder with -Dir or -Vault."
    }
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

function New-Shortcut([string]$Folder) {
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $Folder "fastcursor.lnk"))
    $link.TargetPath = "$venv\Scripts\fastcursorw.exe"
    $link.WorkingDirectory = $data
    $link.Description = "Control Windows from spoken or typed commands"
    $link.Save()
}

# Check everything first, so that a mistake does not cost minutes.

$identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -and -not $AllowElevated) {
    throw "This window runs as administrator. Open a normal PowerShell window and start the script again."
}

if (-not $Dir) {
    $second = ([IO.DriveInfo]"D").DriveType -eq "Fixed"  # not a DVD drive or a USB stick
    $Dir = if ($second) { "D:\fastcursor" } else { Join-Path $env:USERPROFILE "fastcursor" }
}
$Dir = Get-FullPath $Dir
$venv = Join-Path $Dir "venv"
$data = Join-Path $Dir "data"
$venvPython = "$venv\Scripts\python.exe"

if ($Vault) {
    $Vault = Get-FullPath $Vault
    $parent = Split-Path $Vault
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        throw "$parent does not exist. Check the path of your vault."
    }
}

$running = Get-Process fastcursor, fastcursorw, python, pythonw -ErrorAction SilentlyContinue |
    Where-Object { "$($_.Path)".StartsWith($venv, "OrdinalIgnoreCase") }
if ($running) { throw "fastcursor is running. Quit it from the tray icon, then start this script again." }

if (-not (Test-Python $venvPython "tkinter, pip")) {  # new, only half made, or its Python was removed
    $python = $null
    $candidates = ("py", "-3.13"), ("py", "-3.14"), ("py", "-3.15"), ("py", "-3.12"),  # the tests use 3.13
        @("python"), @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe")
    foreach ($candidate in $candidates) {
        if (Test-Python $candidate "tkinter, ensurepip") { $python = $candidate; break }
    }
    if (-not $python) {
        throw "Python 3.12 or newer (64-bit, with tkinter) was not found. " +
            "Install it and open a new PowerShell window: winget install --id Python.Python.3.13 --scope user"
    }
    Write-Host "Creating $venv with $python"
    $program = $python[0]
    $options = @($python | Select-Object -Skip 1)
    Invoke-Checked "Creating the environment" { & $program @options -m venv --clear $venv }
}
Write-Host "Installing. The Agent SDK is large, so this can take a few minutes on a hard disk."
$options = "--quiet", "--disable-pip-version-check", "--no-warn-script-location", "--upgrade"
Invoke-Checked "Installing" { & $venvPython -m pip install @options $PSScriptRoot }
Invoke-Checked "Reading the settings" { & $venvPython -c "from fastcursor.config import load; load()" }

if ($Vault) {
    New-Item -ItemType Directory -Force $Vault | Out-Null
    $file = Join-Path $data "settings.toml"
    $line = 'vault_dir = "' + $Vault.Replace('\', '\\') + '"'
    $old = '(?m)^vault_dir[ \t]*=[^\r\n]*'
    $text = [IO.File]::ReadAllText($file)
    if ($text -match $old) { $text = $text -replace $old, $line.Replace('$', '$$') } else { $text = "$line`r`n$text" }
    [IO.File]::WriteAllText($file, $text)  # UTF-8 without a byte order mark in every PowerShell version
}

if (-not $NoVoice) {
    try { Invoke-Checked "Getting the speech model" { & "$venv\Scripts\fastcursor.exe" get-voice } }
    catch { Write-Warning "$_ Everything except voice commands works. Start this script again to get them." }
}

New-Shortcut ([Environment]::GetFolderPath("Programs"))
if ($Autostart) { New-Shortcut ([Environment]::GetFolderPath("Startup")) }

Write-Host "Installed in $Dir. Start it from the Start menu: fastcursor"
Write-Host "Your settings and routes: $data"
Write-Host "To check the installation again: & '$venv\Scripts\fastcursor.exe' doctor"
if (-not $NoDoctor) {
    $ErrorActionPreference = "Continue"
    & "$venv\Scripts\fastcursor.exe" doctor
    exit $LASTEXITCODE
}
