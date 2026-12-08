[CmdletBinding()]
param(
    [switch]$SkipModel,
    [ValidateNotNullOrEmpty()][string]$Model = $(if ($env:CONTEXTTRACE_OLLAMA_MODEL) { $env:CONTEXTTRACE_OLLAMA_MODEL } else { "qwen2.5:3b" })
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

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

# 기존 설치 경로를 먼저 확인해 준비된 앱을 다시 설치하지 않는다.
function Get-OllamaPath {
    $Command = Get-Command "ollama.exe" -ErrorAction SilentlyContinue
    if ($Command) { return $Command.Source }
    $Candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"),
        (Join-Path $env:LOCALAPPDATA "Ollama\ollama.exe"),
        (Join-Path $env:ProgramFiles "Ollama\ollama.exe")
    )
    return ($Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1)
}

function Test-OllamaApi {
    try {
        $Tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
        return ($Tags.models -is [array])
    } catch {
        return $false
    }
}

Write-Step "Ollama 설치 확인"
$Ollama = Get-OllamaPath
if (-not $Ollama) {
    $InstallerScript = Join-Path $env:TEMP ("gangsearch-ollama-" + [guid]::NewGuid().ToString("N") + ".ps1")
    Write-Host "공식 Ollama 설치 스크립트를 다운로드합니다."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    try {
        Invoke-WebRequest -Uri "https://ollama.com/install.ps1" -OutFile $InstallerScript -UseBasicParsing
        $PowerShell = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
        Invoke-Checked $PowerShell @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $InstallerScript)
    } finally {
        Remove-Item -LiteralPath $InstallerScript -Force -ErrorAction SilentlyContinue
    }
    $Ollama = Get-OllamaPath
}

if (-not $Ollama) {
    throw "Ollama 설치 후 실행 파일을 찾지 못했습니다. 새 PowerShell을 열어 다시 실행해 주세요."
}

# 설치 검사가 대상으로 삼는 로컬 서버에서만 serve와 pull을 수행한다.
$PreviousHost = $env:OLLAMA_HOST
try {
    $env:OLLAMA_HOST = "127.0.0.1:11434"

    Write-Step "Ollama 로컬 서버 연결"
    if (-not (Test-OllamaApi)) {
        Start-Process -FilePath $Ollama -ArgumentList @("serve") -WindowStyle Hidden
    }

    $Deadline = (Get-Date).AddSeconds(90)
    while (-not (Test-OllamaApi) -and (Get-Date) -lt $Deadline) {
        Start-Sleep -Seconds 2
    }
    if (-not (Test-OllamaApi)) {
        throw "Ollama 서버가 90초 안에 준비되지 않았습니다. Ollama 앱 또는 포트 11434를 확인해 주세요."
    }

    if (-not $SkipModel) {
        Write-Step "답변 생성 모델 $Model 준비"
        # 태그를 생략한 ollama pull은 결과 목록에 :latest로 표시된다.
        $ExpectedModel = if (($Model -split '/')[-1].Contains(':')) { $Model } else { "${Model}:latest" }
        $Tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10
        if ($ExpectedModel -notin $Tags.models.name) {
            Write-Host "모델 다운로드가 시작됩니다. 네트워크와 디스크 여유 공간에 따라 시간이 걸릴 수 있습니다."
            Invoke-Checked $Ollama @("pull", $Model)
            $Tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10
            if ($ExpectedModel -notin $Tags.models.name) {
                throw "Ollama 연결은 되었지만 $Model 모델을 확인하지 못했습니다."
            }
        }
        Write-Host "$Model 모델이 준비되었습니다." -ForegroundColor Green
    }
    Write-Host "Ollama 로컬 서버 연결을 확인했습니다." -ForegroundColor Green
} finally {
    $env:OLLAMA_HOST = $PreviousHost
}
