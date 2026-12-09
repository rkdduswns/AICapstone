# 배포 ZIP의 일반 Client를 처음 실행하고 같은 Windows 사용자로 재실행하는 설치 검증.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_OS -ne 'Windows' -or $env:OLLAMA_TEST_RUNNER -ne 'github-hosted') {
    throw 'This test installs Ollama and is restricted to a fresh GitHub-hosted Windows VM.'
}

$root = Split-Path $PSScriptRoot -Parent
$packageBase = Join-Path $env:RUNNER_TEMP ('gangsearch-setup-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath (Join-Path $root 'dist/강써치-Windows-x64.zip') -DestinationPath $packageBase
$package = Join-Path $packageBase '강써치-Windows-x64'
$clientExe = Join-Path $package '강써치-Client.exe'
$model = 'qwen2.5:3b'
$modelDir = Join-Path $env:USERPROFILE '.ollama/models'
$eventId = 'GangSearchOllamaProcessStart'
$report = [ordered]@{ model = $model; first_ready = $false; restart_ready = $false }
$report.commit = (Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $package 'BUILD.json') | ConvertFrom-Json).commit
$client = $null

function Read-LocalJson([string]$Uri) {
    try { return Invoke-RestMethod -Uri $Uri -NoProxy -TimeoutSec 3 } catch { return $null }
}

function Stop-TestClient($Process) {
    # 설치한 Ollama는 계속 실행한다. onefile Client 자식만 정리하면 Backend는 소유자 종료를 감지한다.
    if (-not $Process -or $Process.HasExited) { return }
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($Process.Id) AND Name='강써치-Client.exe'")
    foreach ($child in $children) { Stop-Process -Id $child.ProcessId -Force -ErrorAction SilentlyContinue }
    if (-not $Process.WaitForExit(10000)) { $Process.Kill(); $Process.WaitForExit() }
}

function Wait-ModelReady($Process, [int]$Minutes) {
    $deadline = [DateTime]::UtcNow.AddMinutes($Minutes)
    $nextProgress = [DateTime]::UtcNow
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($Process.HasExited) { throw "Normal Client exited early: $($Process.ExitCode)" }
        $tags = Read-LocalJson 'http://127.0.0.1:11434/api/tags'
        $entry = @($tags.models | Where-Object { $_.name -eq $model }) | Select-Object -First 1
        if ($entry -and $entry.digest) {
            $reply = Read-LocalJson 'http://127.0.0.1:8765/ai/status'
            if ($reply.ok -and $reply.data.status -eq 'ready' -and $reply.data.model -eq $model) { return $entry.digest }
        }
        if ([DateTime]::UtcNow -ge $nextProgress) {
            Write-Host "Waiting for the packaged Client to prepare $model ($([DateTime]::UtcNow.ToString('HH:mm:ss')) UTC)"
            $nextProgress = [DateTime]::UtcNow.AddMinutes(1)
        }
        Start-Sleep -Seconds 2
    }
    throw "Timed out waiting for configured model in Ollama and packaged Backend."
}

function Get-SetupStarts($Process) {
    # 첫 실행에서도 같은 이벤트를 확인해 재실행 시의 0건 판정을 검증한다.
    $ids = @($Process.Id)
    $ids += @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$($Process.Id) AND Name='강써치-Client.exe'" |
              Select-Object -ExpandProperty ProcessId)
    return @(Get-Event -SourceIdentifier $eventId -ErrorAction SilentlyContinue |
             Where-Object { $_.SourceEventArgs.NewEvent.ParentProcessId -in $ids }).Count
}

function Get-ModelFiles {
    # 본문을 읽지 않고 모델 파일의 변경 여부를 비교한다.
    return @(Get-ChildItem -LiteralPath $modelDir -Recurse -File | Sort-Object FullName |
             ForEach-Object { "$($_.FullName)|$($_.Length)|$($_.LastWriteTimeUtc.Ticks)" })
}

try {
    foreach ($line in Get-Content -LiteralPath (Join-Path $package 'SHA256SUMS.txt') -Encoding utf8) {
        if ($line -notmatch '^([a-f0-9]{64})  (강써치-(Client|Backend)\.exe)$') { throw 'Invalid package checksum entry' }
        $expected, $name = $Matches[1], $Matches[2]
        if ((Get-FileHash -LiteralPath (Join-Path $package $name)).Hash -ne $expected) { throw "Checksum mismatch: $name" }
    }
    $locations = @("$env:LOCALAPPDATA/Programs/Ollama/ollama.exe", "$env:LOCALAPPDATA/Ollama/ollama.exe",
                   "$env:ProgramFiles/Ollama/ollama.exe")
    if ((Get-Command ollama.exe -ErrorAction SilentlyContinue) -or ($locations | Where-Object { Test-Path -LiteralPath $_ }) -or
        (Get-Process -Name ollama -ErrorAction SilentlyContinue) -or (Read-LocalJson 'http://127.0.0.1:11434/api/tags') -or
        (Read-LocalJson 'http://127.0.0.1:8765/health') -or
        ((Test-Path -LiteralPath $modelDir) -and (Get-ModelFiles).Count -gt 0)) {
        throw 'The runner already has Ollama, a saved model, or a running GangSearch server.'
    }
    $report.clean_start = $true
    Register-CimIndicationEvent -Query "SELECT * FROM Win32_ProcessStartTrace WHERE ProcessName='powershell.exe'" -SourceIdentifier $eventId
    $client = Start-Process -FilePath $clientExe -WorkingDirectory $package -WindowStyle Hidden -PassThru
    $report.digest = Wait-ModelReady $client 17
    $report.first_ready = $true
    $report.first_setup_starts = Get-SetupStarts $client
    if ($report.first_setup_starts -lt 1) { throw 'No setup PowerShell process was observed under the normal Client.' }
    $files = Get-ModelFiles
    if ($files.Count -lt 2) { throw 'The installed Ollama model was not found on disk.' }
    Stop-TestClient $client
    $client = $null
    $limit = [DateTime]::UtcNow.AddSeconds(30)
    while (Read-LocalJson 'http://127.0.0.1:8765/health') {
        if ([DateTime]::UtcNow -ge $limit) { throw 'First Client did not release its owned Backend.' }
        Start-Sleep -Seconds 1
    }
    if (-not (Read-LocalJson 'http://127.0.0.1:11434/api/tags')) { throw 'Ollama server stopped during Client restart.' }
    Get-Event -SourceIdentifier $eventId -ErrorAction SilentlyContinue | Remove-Event
    $client = Start-Process -FilePath $clientExe -WorkingDirectory $package -WindowStyle Hidden -PassThru
    $digest = Wait-ModelReady $client 2
    Start-Sleep -Seconds 12
    $report.second_setup_starts = Get-SetupStarts $client
    $report.restart_ready = $true
    if ($client.HasExited -or $digest -ne $report.digest -or $report.second_setup_starts -ne 0 -or
        (Compare-Object $files (Get-ModelFiles))) {
        throw 'Normal restart did not reuse the installed model without running setup.'
    }
    $report.reused_model_without_setup = $true
    python (Join-Path $PSScriptRoot 'verify_packaged_answer.py')
    if ($LASTEXITCODE -ne 0) { throw 'Packaged Korean DOCX question and answer verification failed.' }
    $report.korean_docx_answer_cited = $true
} finally {
    $diagnostic = Read-LocalJson 'http://127.0.0.1:8765/ai/status'
    $localTags = Read-LocalJson 'http://127.0.0.1:11434/api/tags'
    $report.last_backend_model_status = $diagnostic.data.status
    $report.ollama_reachable = $null -ne $localTags
    if ($client -and -not $client.HasExited) { $report.last_client_setup_starts = Get-SetupStarts $client }
    Stop-TestClient $client
    Unregister-Event -SourceIdentifier $eventId -ErrorAction SilentlyContinue
    $report | ConvertTo-Json | Tee-Object -FilePath (Join-Path $root 'build/ollama-startup.json')
}
