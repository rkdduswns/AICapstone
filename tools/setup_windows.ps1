[CmdletBinding()]
param(
    [switch]$SkipOllama,
    [switch]$SkipModel,
    [switch]$NoLaunch
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Invoke-Checked([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "명령 실행 실패: $File (exit code $LASTEXITCODE)"
    }
}

function Get-PythonPath {
    $Existing = Join-Path $Root ".venv\Scripts\python.exe"
    if (Test-Path $Existing) {
        return $Existing
    }

    $Py = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if (-not $Py) {
        $Winget = Get-Command "winget.exe" -ErrorAction SilentlyContinue
        if (-not $Winget) {
            throw "Python Launcher와 winget을 찾지 못했습니다. Python 3.11 이상을 설치한 뒤 다시 실행해 주세요."
        }
        Write-Step "Python 3.12 사용자 설치"
        Invoke-Checked $Winget.Source @(
            "install", "--id", "Python.Python.3.12", "--exact", "--scope", "user",
            "--silent", "--accept-package-agreements", "--accept-source-agreements"
        )
        $Py = Get-Command "py.exe" -ErrorAction SilentlyContinue
        if (-not $Py) {
            $Candidates = @(
                (Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe"),
                (Join-Path $env:WINDIR "py.exe")
            )
            $PyPath = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
            if (-not $PyPath) {
                throw "Python 설치는 끝났지만 Python Launcher를 찾지 못했습니다. 새 PowerShell을 열어 다시 실행해 주세요."
            }
            $Py = [pscustomobject]@{ Source = $PyPath }
        }
    }

    $VersionOutput = & $Py.Source -3.12 --version 2>$null
    if ($LASTEXITCODE -eq 0) {
        Invoke-Checked $Py.Source @("-3.12", "-m", "venv", (Join-Path $Root ".venv"))
    } else {
        $VersionOutput = & $Py.Source -3 --version 2>$null
        if ($LASTEXITCODE -ne 0 -or $VersionOutput -notmatch '^Python (3\.(1[1-9]|[2-9][0-9])|[4-9]\.)') {
            throw "Python 3.11 이상을 찾지 못했습니다."
        }
        Invoke-Checked $Py.Source @("-3", "-m", "venv", (Join-Path $Root ".venv"))
    }
    return $Existing
}


Write-Step "Python 환경 준비"
$Python = Get-PythonPath
Invoke-Checked $Python @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $Python @("-m", "pip", "install", "-e", ".[dev,ml]")

Write-Step "E5 의미 검색 모델 준비"
$EmbeddingCheck = "from backend.embedding import EmbeddingService; vector = EmbeddingService().embed_query('ContextTrace 설치 확인'); assert len(vector) == 384; print('E5 준비 완료:', len(vector))"
Invoke-Checked $Python @("-c", $EmbeddingCheck)

if (-not $SkipOllama) {
    $OllamaSetup = Join-Path $PSScriptRoot "setup_ollama_windows.ps1"
    $PowerShell = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
    $OllamaArguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $OllamaSetup)
    if ($SkipModel) { $OllamaArguments += "-SkipModel" }
    Invoke-Checked $PowerShell $OllamaArguments
}

Write-Step "Chrome 연결은 수동 설정으로 유지"
Write-Host "확장 프로그램 폴더: $Root\src\browser\extension"
Write-Host "Chrome에서 chrome://extensions 를 열고 개발자 모드 -> 압축해제된 확장 프로그램 로드로 위 폴더를 선택하세요."
Write-Host "Native Messaging 연결은 tools\setup_chrome.ps1 안내를 따르세요."

if (-not $NoLaunch) {
    Write-Step "ContextTrace 실행"
    Start-Process -FilePath $Python -ArgumentList @("-m", "client") -WorkingDirectory $Root
}

Write-Host ""
Write-Host "설치와 연결 확인이 완료되었습니다." -ForegroundColor Green
