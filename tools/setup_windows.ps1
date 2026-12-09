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

# 버전 확인에 실패한 후보는 건너뛴다. 구형 Windows PowerShell에서도 stderr가 설치를 중단하지 않게 한다.
function Test-PythonVersion([string]$File, [string[]]$Prefix) {
    $ErrorActionPreference = "Continue"
    & $File @Prefix -c "import sys; sys.exit(sys.version_info < (3, 11))" *> $null
    return ($LASTEXITCODE -eq 0)
}

function Find-Python {
    # 이미 설치된 3.12를 우선 사용하고 지원되는 다른 Python 3도 재사용한다.
    $Launcher = Get-Command "py.exe" -CommandType Application -ErrorAction SilentlyContinue
    if ($Launcher) {
        foreach ($Selector in @("-3.12", "-3")) {
            if (Test-PythonVersion $Launcher.Source @($Selector)) {
                return @{ File = $Launcher.Source; Prefix = @($Selector) }
            }
        }
    }
    # winget 실행 직후에는 기존 PowerShell의 PATH가 아직 갱신되지 않을 수 있다.
    $Candidates = @((Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"))
    $Command = Get-Command "python.exe" -CommandType Application -ErrorAction SilentlyContinue
    if ($Command -and $Command.Source -ne (Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps\python.exe")) {
        $Candidates += $Command.Source
    }
    foreach ($Candidate in $Candidates) {
        if ((Test-Path -LiteralPath $Candidate) -and (Test-PythonVersion $Candidate @())) {
            return @{ File = $Candidate; Prefix = @() }
        }
    }
}

# 경로는 설치 로그가 흐르는 함수의 출력에서 얻지 않고 처음부터 고정한다.
Write-Step "Python 환경 준비"
$Venv = Join-Path $Root ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    $Runtime = Find-Python
    if (-not $Runtime) {
        $Winget = Get-Command "winget.exe" -CommandType Application -ErrorAction SilentlyContinue
        if (-not $Winget) {
            throw "Python 3.11 이상을 설치한 뒤 다시 실행해 주세요. 자동 설치에는 winget이 필요합니다."
        }
        Write-Step "Python 3.12 사용자 설치"
        Invoke-Checked $Winget.Source @(
            "install", "--id", "Python.Python.3.12", "--exact", "--scope", "user",
            "--silent", "--accept-package-agreements", "--accept-source-agreements"
        )
        $Runtime = Find-Python
        if (-not $Runtime) {
            throw "설치된 Python을 찾지 못했습니다. 새 PowerShell을 열어 다시 실행해 주세요."
        }
    }
    Invoke-Checked $Runtime.File ($Runtime.Prefix + @("-m", "venv", $Venv))
}
if (-not (Test-PythonVersion $Python @())) {
    throw "프로젝트의 .venv에 Python 3.11 이상이 필요합니다. 가상환경을 확인해 주세요."
}
Invoke-Checked $Python @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Checked $Python @("-m", "pip", "install", "-e", ".[dev,ml]")

Write-Step "E5 의미 검색 모델 준비"
$EmbeddingCheck = "from backend.embedding import EmbeddingService; vector = EmbeddingService().embed_query('강써치 설치 확인'); assert len(vector) == 384; print('E5 준비 완료:', len(vector))"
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
Write-Host "강써치 확장과 Backend에는 같은 연결 토큰을 설정하세요. 자세한 절차: docs\dev\history-source-linking.md"

if (-not $NoLaunch) {
    Write-Step "강써치 실행"
    $ClientArguments = @("-m", "client")
    if ($SkipOllama -or $SkipModel) { $ClientArguments += "--skip-ollama-setup" }
    Start-Process -FilePath $Python -ArgumentList $ClientArguments -WorkingDirectory $Root
}

Write-Host ""
Write-Host "강써치 환경 준비가 완료되었습니다." -ForegroundColor Green
