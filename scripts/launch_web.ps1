$ErrorActionPreference = 'Stop'

$scriptPath = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectPath = Split-Path -Parent $scriptPath
$pythonPath = Join-Path $projectPath '.venv\Scripts\python.exe'
$appPath = Join-Path $projectPath 'web_app.py'
$webUrl = 'http://127.0.0.1:8501/'
$runtimePath = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'GNSS-Web'
$standardLog = Join-Path $runtimePath 'streamlit-output.log'
$errorLog = Join-Path $runtimePath 'streamlit-error.log'

function Test-GnssWeb {
    try {
        $response = Invoke-WebRequest -Uri $webUrl -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -ge 200 -and $response.StatusCode -lt 500
    }
    catch {
        return $false
    }
}

function Show-LaunchError([string]$message) {
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show(
        $message,
        'GNSS Web App',
        [System.Windows.MessageBoxButton]::OK,
        [System.Windows.MessageBoxImage]::Error
    ) | Out-Null
}

if (-not (Test-Path -LiteralPath $pythonPath) -or -not (Test-Path -LiteralPath $appPath)) {
    Show-LaunchError 'The app is not installed yet. Follow WINDOWS_WEB_GUIDE.md to create .venv and install requirements.'
    exit 1
}

New-Item -ItemType Directory -Force -Path $runtimePath | Out-Null

if (-not (Test-GnssWeb)) {
    Start-Process -FilePath $pythonPath `
        -ArgumentList @('-m', 'streamlit', 'run', $appPath, '--server.headless', 'true', '--server.address', '127.0.0.1', '--server.port', '8501') `
        -WorkingDirectory $projectPath `
        -WindowStyle Hidden `
        -RedirectStandardOutput $standardLog `
        -RedirectStandardError $errorLog

    $started = $false
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 500
        if (Test-GnssWeb) {
            $started = $true
            break
        }
    }

    if (-not $started) {
        Show-LaunchError "The web app could not start. Check the log: $errorLog"
        exit 1
    }
}

Start-Process $webUrl
