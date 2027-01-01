# Sets up and starts OpsSaathi on Windows. Run it in PowerShell from this folder:
#   powershell -ExecutionPolicy Bypass -File run.ps1
# The first run installs the libraries, so it takes some minutes. After that it starts quickly.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    $found = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        # Listing the versions is safe. Asking for a missing one could start an installation.
        $found = [bool]((py -0p | Out-String) -match "3\.11")
    }
    if ($found) {
        py -3.11 -m venv .venv
    } elseif ((Get-Command python -ErrorAction SilentlyContinue) -and ((python --version | Out-String) -match "3\.11\.")) {
        python -m venv .venv
    } else {
        Write-Host "Python 3.11 is needed. Get it from https://www.python.org/downloads/ and run this again."
        exit 1
    }
    if ($LASTEXITCODE -ne 0) { Write-Host "The Python environment could not be created."; exit 1 }
}

# Installs only what is missing, so an interrupted first run is repaired here.
Write-Host "Checking the libraries..."
& $python -m pip install --quiet --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "The libraries could not be installed. Check the internet connection."; exit 1 }

if (-not (Test-Path ".env") -and -not $env:LLM_API_KEY) {
    Copy-Item ".env.example" ".env"
    Write-Host "I created the file .env. Put your Gemini key in it, after LLM_API_KEY=, and run this again."
    Write-Host "A free key: https://aistudio.google.com/apikey"
    exit 1
}

Write-Host "Starting. The app opens in your browser. Press Ctrl+C here to stop it."
& $python -m streamlit run streamlit_app.py --server.address localhost
