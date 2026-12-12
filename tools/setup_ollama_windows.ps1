[CmdletBinding()]
param(
    [switch]$SkipModel,
    [ValidateNotNullOrEmpty()][string]$Model = $(if ($env:CONTEXTTRACE_OLLAMA_MODEL) { $env:CONTEXTTRACE_OLLAMA_MODEL } else { "qwen2.5:3b" }),
    [ValidateNotNullOrEmpty()][string]$Endpoint = $(if ($env:CONTEXTTRACE_OLLAMA_URL) { $env:CONTEXTTRACE_OLLAMA_URL } else { "http://127.0.0.1:11434" })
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
    $Command = Get-Command "ollama.exe" -CommandType Application -ErrorAction SilentlyContinue
    if ($Command) { return $Command.Source }
    $Candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"),
        (Join-Path $env:LOCALAPPDATA "Ollama\ollama.exe"),
        (Join-Path $env:ProgramFiles "Ollama\ollama.exe")
    )
    if ($env:OLLAMA_INSTALL_DIR) {
        $Candidates = @((Join-Path $env:OLLAMA_INSTALL_DIR "ollama.exe")) + $Candidates
    }
    return ($Candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1)
}

# 이 주소는 Backend가 실제 사용하는 HTTP loopback 하나만 가리켜야 한다.
if ($Endpoint -notmatch '^http://(localhost|[0-9.]+|\[[0-9a-f:.]+\])(?::[0-9]{1,5})?/*$') {
    throw "로컬 Ollama HTTP 주소가 필요합니다."
}
$Server = [uri]$Endpoint
$ServerAddress = $null
if ($Server.Port -lt 1 -or ($Server.Host -ne "localhost" -and (
    -not [Net.IPAddress]::TryParse($Server.Host.Trim('[', ']'), [ref]$ServerAddress) -or
    -not [Net.IPAddress]::IsLoopback($ServerAddress)))) {
    throw "로컬 Ollama HTTP 주소가 필요합니다."
}
if ($Model.Length -gt 255 -or $Model -cnotmatch '^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?$') {
    throw "유효한 Ollama 모델 이름이 필요합니다."
}
$BaseUrl = $Server.GetLeftPart([UriPartial]::Authority)
$ExpectedModel = if (($Model -split '/')[-1].Contains(':')) { $Model } else { "${Model}:latest" }

function Invoke-OllamaApi([string]$Route, [int]$TimeoutMs, [string]$Body) {
    $Request = [Net.HttpWebRequest]::Create("$BaseUrl$Route")
    $Request.Proxy = $null
    $Request.AllowAutoRedirect = $false
    $Request.Timeout = $TimeoutMs
    $Request.ReadWriteTimeout = $TimeoutMs
    if ($Body) {
        $Request.Method = "POST"
        $Request.ContentType = "application/json"
        $Bytes = [Text.Encoding]::UTF8.GetBytes($Body)
        $Request.ContentLength = $Bytes.Length
        $Stream = $Request.GetRequestStream()
        try { $Stream.Write($Bytes, 0, $Bytes.Length) } finally { $Stream.Dispose() }
    }
    $Response = $Request.GetResponse()
    try {
        if ($Response.StatusCode -ne 200) { throw "Ollama HTTP $([int]$Response.StatusCode)" }
        $Reader = [IO.StreamReader]::new($Response.GetResponseStream())
        try { return ($Reader.ReadToEnd() | ConvertFrom-Json) } finally { $Reader.Dispose() }
    } finally { $Response.Dispose() }
}

function Get-OllamaTags {
    try {
        $Tags = Invoke-OllamaApi "/api/tags" 3000
    } catch [Net.WebException] {
        if ($_.Exception.Response) { $_.Exception.Response.Dispose() }
        if ($_.Exception.Status -eq [Net.WebExceptionStatus]::ConnectFailure -and
            $_.Exception.GetBaseException() -is [Net.Sockets.SocketException] -and
            $_.Exception.GetBaseException().SocketErrorCode -eq [Net.Sockets.SocketError]::ConnectionRefused) {
            return $null
        }
        throw
    }
    if ($Tags.models -isnot [array]) { throw "Ollama 모델 목록을 확인할 수 없습니다." }
    return $Tags
}

function Install-Ollama {
    $InstallerScript = Join-Path $env:TEMP ("gangsearch-ollama-" + [guid]::NewGuid().ToString("N") + ".ps1")
    Write-Step "공식 Ollama 설치 프로그램 다운로드"
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $PreviousUninstall = $env:OLLAMA_UNINSTALL
    $PreviousModules = $env:PSModulePath
    try {
        $env:OLLAMA_UNINSTALL = $null
        # 배포본을 PowerShell 7에서 열어도 Windows PowerShell 5.1의 서명 검증 모듈을 사용한다.
        $env:PSModulePath = Join-Path $PSHOME "Modules"
        Import-Module (Join-Path $env:PSModulePath "Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1") -ErrorAction Stop
        Invoke-WebRequest -Uri "https://ollama.com/install.ps1" -OutFile $InstallerScript -UseBasicParsing
        $Signature = Get-AuthenticodeSignature -LiteralPath $InstallerScript
        if ($Signature.Status -ne "Valid" -or
            $Signature.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false) -ne "Ollama Inc.") {
            throw "공식 Ollama 설치 프로그램의 서명을 확인할 수 없습니다."
        }
        $PowerShell = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
        Invoke-Checked $PowerShell @("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", $InstallerScript)
    } finally {
        $env:PSModulePath = $PreviousModules
        $env:OLLAMA_UNINSTALL = $PreviousUninstall
        Remove-Item -LiteralPath $InstallerScript -Force -ErrorAction SilentlyContinue
    }
}

# 첫 다운로드 중 앱을 다시 열어도 다음 도우미는 준비된 상태를 재확인한다.
$UserId = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$Mutex = [Threading.Mutex]::new($false, "Local\GangSearch-OllamaSetup-$UserId")
$Locked = $false
$PreviousHost = $env:OLLAMA_HOST
try {
    try { $Locked = $Mutex.WaitOne([TimeSpan]::FromHours(2)) }
    catch [Threading.AbandonedMutexException] { $Locked = $true }
    if (-not $Locked) { throw "진행 중인 Ollama 설치가 끝나지 않았습니다." }
    $env:OLLAMA_HOST = "$($Server.Host):$($Server.Port)"
    $Tags = Get-OllamaTags
    if (-not $Tags) {
        $Ollama = Get-OllamaPath
        if (-not $Ollama) {
            Install-Ollama
            $Ollama = Get-OllamaPath
        }
        $Tags = Get-OllamaTags
        if (-not $Tags) {
            if (-not $Ollama) { throw "설치된 Ollama 실행 파일을 찾지 못했습니다." }
            Write-Step "Ollama 로컬 서버 시작"
            Start-Process -FilePath $Ollama -ArgumentList @("serve") -WindowStyle Hidden
            $Deadline = (Get-Date).AddSeconds(90)
            do {
                Start-Sleep -Seconds 1
                $Tags = Get-OllamaTags
            } until ($Tags -or (Get-Date) -ge $Deadline)
            if (-not $Tags) { throw "Ollama 서버에 연결할 수 없습니다." }
        }
    }
    if (-not $SkipModel -and $ExpectedModel -cnotin @($Tags.models.name)) {
        Write-Step "$Model 모델 다운로드"
        $Payload = @{model = $Model; stream = $false} | ConvertTo-Json -Compress
        $Result = Invoke-OllamaApi "/api/pull" 7200000 $Payload
        $Tags = Get-OllamaTags
        if ($Result.status -ne "success" -or $ExpectedModel -cnotin @($Tags.models.name)) {
            throw "다운로드 후 $Model 모델을 확인할 수 없습니다."
        }
    }
    Write-Host "Ollama 준비가 완료되었습니다." -ForegroundColor Green
} finally {
    $env:OLLAMA_HOST = $PreviousHost
    if ($Locked) { $Mutex.ReleaseMutex() }
    $Mutex.Dispose()
}
