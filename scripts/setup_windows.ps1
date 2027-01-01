# Sets up the whole app on a Windows computer. Run by setup.cmd in the package made by scripts/pack_windows.py.
# Safe to run again: finished steps are skipped. ASCII only (Windows PowerShell 5 reads it without a BOM).
param(
    [string]$Dest = "$HOME\jobsearch",       # not the Desktop: OneDrive often syncs that one
    [string]$Model = "",                     # empty = the best Qwen4 for this computer's memory
    [switch]$NoWindows                       # automatic test: open no key window and no Chrome
)
$Package = $PSScriptRoot
$Info = Get-Content "$Package\package.json" -Raw -Encoding UTF8 | ConvertFrom-Json
Start-Transcript "$Package\setup.log" -Append | Out-Null

function Say($t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Fail($t) { Write-Host "STOPPED: $t" -ForegroundColor Red; Write-Host "Run setup again after fixing it: finished steps are skipped."; Stop-Transcript | Out-Null; exit 1 }
function Update-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function First-File($paths) { $paths | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1 }
function Find-Git { $c = Get-Command git -ErrorAction SilentlyContinue; if ($c) { $c.Source } else { First-File "$env:ProgramFiles\Git\cmd\git.exe", "$env:LOCALAPPDATA\Programs\Git\cmd\git.exe" } }
function Find-Python {
    $p = First-File "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:ProgramFiles\Python312\python.exe"
    if (-not $p -and (Get-Command py -ErrorAction SilentlyContinue)) { $p = cmd /c "py -3.12 -c `"import sys; print(sys.executable)`" 2>nul" }
    if (-not $p -and (Get-Command python -ErrorAction SilentlyContinue)) { $p = cmd /c "python -c `"import sys; print(sys.executable if sys.version_info[:2] == (3, 12) else '')`" 2>nul" }
    $p
}
function Find-Chrome { First-File "$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe" }
function Find-Office { First-File "$env:ProgramFiles\LibreOffice\program\soffice.com" }
function Find-Ollama { $c = Get-Command ollama -ErrorAction SilentlyContinue; if ($c) { $c.Source } else { First-File "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" } }

function Need($name, $id, $find) {
    if (& $find) { Write-Host "$name is installed"; return }
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) { Fail "winget is missing. Install 'App Installer' from the Microsoft Store." }
    Write-Host "Installing $name (press Yes if Windows asks)..."
    winget install --id $id -e --source winget --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
    Update-Path
    if (-not (& $find)) { Fail "$name was not installed." }
}

Say "1 of 7  Programs"
Need "Git" "Git.Git" ${function:Find-Git}
Need "Python 3.12" "Python.Python.3.12" ${function:Find-Python}
Need "Chrome" "Google.Chrome" ${function:Find-Chrome}
Need "LibreOffice" "TheDocumentFoundation.LibreOffice" ${function:Find-Office}
Need "Ollama" "Ollama.Ollama" ${function:Find-Ollama}
$Git = Find-Git; $Python = Find-Python; $Ollama = Find-Ollama

Say "2 of 7  Code from GitHub"
if (-not (Test-Path "$Dest\.git")) {
    & $Git clone --branch $Info.branch $Info.repo $Dest
    if ($LASTEXITCODE -ne 0) { Fail "the code could not be downloaded." }
    if ($Info.git_name) { & $Git -C $Dest config user.name $Info.git_name }
    if ($Info.git_email) { & $Git -C $Dest config user.email $Info.git_email }
} else { Write-Host "Already in $Dest" }

Say "3 of 7  Python packages"
$Py = "$Dest\.venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { & $Python -m venv "$Dest\.venv" }
& $Py -m pip install --quiet --disable-pip-version-check -e $Dest -c "$Dest\scripts\constraints.txt"
if ($LASTEXITCODE -ne 0) { Fail "the Python packages could not be installed." }

Say "4 of 7  Your data"
$env:PYTHONUTF8 = "1"; $env:PYTHONPATH = "$Dest\src"
& $Py "$Dest\scripts\restore_data.py" "$Package\private" --old-root $Info.old_root
if ($LASTEXITCODE -ne 0) { Fail "your data could not be copied." }
if (Test-Path "$Package\after_restore.py") { & $Py "$Package\after_restore.py" $Dest }

Say "5 of 7  The local model"
$Api = "http://127.0.0.1:11434"
function Test-Ollama { try { Invoke-RestMethod "$Api/api/version" -TimeoutSec 5 | Out-Null; $true } catch { $false } }
function Use-Model($name) {
    # Downloads it, asks one question, and only then makes it this computer's model.
    if ($name -eq "qwen4-small") { & $Ollama create qwen4-small -f "$Dest\config\qwen4.Modelfile" | Out-Host } else { & $Ollama pull $name | Out-Host }
    if ($LASTEXITCODE -ne 0) { return $false }
    $body = @{ model = $name; temperature = 0; reasoning_effort = "none"; max_tokens = 40
               messages = @(@{ role = "user"; content = "In one sentence, what does a robot arm do?" }) } | ConvertTo-Json -Depth 5
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try { $r = Invoke-RestMethod "$Api/v1/chat/completions" -Method Post -Body $body -ContentType "application/json" -TimeoutSec 400 } catch { Write-Host "$name did not answer: $_"; return $false }
    if (-not $r.choices[0].message.content) { return $false }
    Write-Host "$name answered in $([int]$watch.Elapsed.TotalSeconds) seconds, loading included."
    [IO.File]::WriteAllText("$Dest\config\settings.local.toml", "# This computer's model (chosen by setup; not on GitHub)`n[llm]`nmodel = `"$name`"`n")
    return $true
}
if (Test-Path "$Dest\config\settings.local.toml") { Write-Host "Already chosen: $(Select-String 'model = ' "$Dest\config\settings.local.toml" | ForEach-Object Line)" }
else {
    if (-not (Test-Ollama)) {
        Start-Process $Ollama -ArgumentList "serve" -WindowStyle Hidden
        foreach ($i in 1..30) { if (Test-Ollama) { break }; Start-Sleep 2 }
        if (-not (Test-Ollama)) { Fail "Ollama does not start." }
    }
    $ram = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB
    $models = if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { $HOME }
    $disk = (Get-PSDrive (Split-Path $models -Qualifier).TrimEnd(":")).Free / 1GB
    Write-Host ("Memory: {0:n0} GB, free disk: {1:n0} GB" -f $ram, $disk)
    # Full Qwen4 keeps about 23 GB in memory, the small build about 11 GB.
    $try = if ($Model) { @($Model) } else { @() + $(if ($ram -ge 30 -and $disk -ge 45) { "qwen4:35b-a3b" }) + $(if ($ram -ge 15 -and $disk -ge 30) { "qwen4-small" }) + "qwen3.5:4b" | Where-Object { $_ } }
    $ok = $false
    foreach ($m in $try) { Write-Host "Downloading $m ..."; if (Use-Model $m) { $ok = $true; break }; Write-Host "$m does not work here; trying a smaller one." }
    if (-not $ok) { Fail "no model could be set up." }
}

Say "6 of 7  Start the app, now and at every login"
$link = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\Job search.lnk")
$link.TargetPath = "powershell.exe"; $link.WindowStyle = 7
$link.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Dest\scripts\windows_app.ps1`" start"
$link.Save()
powershell -NoProfile -ExecutionPolicy Bypass -File "$Dest\scripts\windows_app.ps1" start
if ($LASTEXITCODE -ne 0) { Fail "the app did not start." }

Say "7 of 7  What only you can do"
if (-not $NoWindows) {
    Start-Process powershell -ArgumentList "-NoProfile -NoExit -Command `"Set-Location '$Dest'; `$env:PYTHONPATH='src'; `$env:PYTHONUTF8='1'; .venv\Scripts\python.exe -m jobsearch.keys gmail; .venv\Scripts\python.exe -m jobsearch.keys tavily; Write-Host 'You can close this window.'`""
    Set-Clipboard "$Dest\extension"
    Start-Process (Find-Chrome) -ArgumentList "chrome://extensions", "http://127.0.0.1:8001/today"
}
Write-Host @"
A. In the other window, paste the two keys:
   Gmail app password: make a new one at https://myaccount.google.com/apppasswords
   Tavily key: copy it from https://app.tavily.com
B. In Chrome, open chrome://extensions (Chrome lets only you add an extension that is not from its store):
   1. Turn on Developer mode (top right)
   2. Press "Load unpacked"
   3. Paste $Dest\extension (already copied) and press Select Folder
The project is in $Dest
DONE
"@
Stop-Transcript | Out-Null
exit 0
