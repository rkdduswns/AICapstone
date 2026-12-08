[CmdletBinding()]
param(
    [switch]$SkipModel,
    [string]$Model = "qwen2.5:3b"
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
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
        return $true
    } catch {
        return $false
    }
}

Write-Step "Ollama 설치 확인"
$Ollama = Get-OllamaPath
if (-not $Ollama) {
    $InstallerScript = Join-Path $env:TEMP "ollama-install-contexttrace.ps1"
    Write-Host "공식 Ollama 설치 스크립트를 다운로드합니다."
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri "https://ollama.com/install.ps1" -OutFile $InstallerScript -UseBasicParsing
    $PowerShell = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
    Invoke-Checked $PowerShell @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $InstallerScript)
    Remove-Item $InstallerScript -Force -ErrorAction SilentlyContinue
    $Ollama = Get-OllamaPath
}

if (-not $Ollama) {
    throw "Ollama 설치 후 실행 파일을 찾지 못했습니다. 새 PowerShell을 열어 다시 실행해 주세요."
}

$OllamaDirectory = Split-Path -Parent $Ollama
if ($env:PATH -notlike "*$OllamaDirectory*") {
    $env:PATH = "$OllamaDirectory;$env:PATH"
}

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
    $Tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10
    $Exists = @($Tags.models | Where-Object {
        $_.name -eq $Model -or $_.model -eq $Model
    }).Count -gt 0
    if (-not $Exists) {
        Write-Host "모델 다운로드가 시작됩니다. 네트워크와 디스크 여유 공간에 따라 시간이 걸릴 수 있습니다."
        Invoke-Checked $Ollama @("pull", $Model)
    }
    $Tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 10
    $Exists = @($Tags.models | Where-Object {
        $_.name -eq $Model -or $_.model -eq $Model
    }).Count -gt 0
    if (-not $Exists) {
        throw "Ollama 연결은 되었지만 $Model 모델을 확인하지 못했습니다."
    }
}

Write-Host "Ollama 연결 및 모델 확인이 완료되었습니다." -ForegroundColor Green
