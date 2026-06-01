$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (!(Test-Path ".venv\Scripts\python.exe")) {
  python -m venv .venv
}

$Python = Join-Path $Root ".venv\Scripts\python.exe"

& $Python -c "import mss, win32gui, win32clipboard, pyautogui, requests" 2>$null
if ($LASTEXITCODE -ne 0) {
  & $Python -m pip install -r requirements.txt
}

& $Python main.py --host 127.0.0.1 --port 8765 --open
