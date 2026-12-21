# Zasya server setup (Windows). Safe to run again at any time.
#   1. creates server\.venv with "py -3" if it does not exist
#   2. installs requirements.txt (Claude SDK, OpenCV, NumPy)
#   3. downloads the YuNet face-detection model if it is missing
#   4. creates config.env from config.env.example (if it doesn't exist yet)
#
# Moderators have their own accounts: after setup, create the first one with
#     start-server.cmd --create-moderator
#
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File server\setup.ps1

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $here '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$modelUrl = 'https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx'
$modelSha256 = '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'  # also checked by imaging.py
$model = Join-Path $here 'models\face_detection_yunet_2023mar.onnx'
$example = Join-Path $here 'config.env.example'
$config = Join-Path $here 'config.env'

# 1. virtual environment
if (-not (Test-Path $python)) {
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
        throw 'The Python launcher "py" was not found. Install Python 3.10 or newer from https://www.python.org/downloads/ (keep "py launcher" ticked) and run this script again.'
    }
    Write-Host 'Creating server\.venv ...'
    & py -3 -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment (py -3 -m venv).' }
}
& $python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
if ($LASTEXITCODE -ne 0) {
    throw 'server\.venv uses Python older than 3.10. Delete server\.venv, install a newer Python and run this script again.'
}

# 2. packages
Write-Host 'Installing Python packages ...'
& $python -m pip install --disable-pip-version-check -r (Join-Path $here 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed (see the messages above).' }

# 3. face-detection model (checked against a known SHA-256: the server loads it on every start)
function Get-Sha256([string]$path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLower() }
if (-not (Test-Path $model) -or (Get-Sha256 $model) -ne $modelSha256) {
    Write-Host 'Downloading the YuNet face-detection model ...'
    New-Item -ItemType Directory -Force (Split-Path $model) | Out-Null
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $partial = "$model.download"
    Invoke-WebRequest -Uri $modelUrl -OutFile $partial -UseBasicParsing
    $hash = Get-Sha256 $partial
    if ($hash -ne $modelSha256) {
        Remove-Item $partial
        throw "The downloaded face model is not the expected file (SHA-256 $hash, expected $modelSha256). Download it manually from $modelUrl into $(Split-Path $model) and check its SHA-256."
    }
    Move-Item -Force $partial $model
}

# 4. settings (an existing config.env is never touched: it holds your secrets)
$newConfig = $false
if (-not (Test-Path $config)) {
    Copy-Item -LiteralPath $example -Destination $config
    $newConfig = $true
}

Write-Host ''
Write-Host 'Setup complete.' -ForegroundColor Green
if ($newConfig) {
    Write-Host "Created $config from config.env.example."
}
Write-Host 'Next steps:'
Write-Host "  1. Open $config and set:"
Write-Host '     - ZASYA_PUBLIC_URL: the address phones use to reach this computer, e.g. http://192.168.1.20:8000'
Write-Host '       (links in confirmation and password-reset emails point there);'
Write-Host '     - ZASYA_SMTP_HOST, _USER, _PASSWORD, _FROM to send those emails. Use an app-specific password,'
Write-Host '       never your mailbox password. Without SMTP the emails are printed in the server window.'
Write-Host '     - optionally ANTHROPIC_API_KEY and ZASYA_AI_CHECK=on for the paid AI photo check.'
Write-Host '     config.env holds secrets: never commit or share it.'
Write-Host '  2. Create the first moderator account:   start-server.cmd --create-moderator'
Write-Host '  3. Start the server:                     start-server.cmd          (add --seed-demo for sample data)'
Write-Host '  4. Moderator page:  http://localhost:8000/admin.html  - sign in with the moderator account.'
Write-Host '  The server prints which photo protections and account settings are active when it starts.'
