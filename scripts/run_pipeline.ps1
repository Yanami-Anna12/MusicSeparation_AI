[CmdletBinding()]
param(
    [string]$InputFile = "",
    [double]$StepSeconds = 4.0,
    [switch]$SkipDownload
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PortablePython = Join-Path $ProjectRoot 'runtime\python.exe'
$Python = if (Test-Path -LiteralPath $PortablePython) { $PortablePython } else { Join-Path $env:USERPROFILE 'miniconda3\envs\musicsplit\python.exe' }
if ($Python -eq $PortablePython) {
    $env:PATH = "$(Join-Path $ProjectRoot 'runtime');$(Join-Path $ProjectRoot 'runtime\Library\bin');$(Join-Path $ProjectRoot 'runtime\Scripts');$(Join-Path $ProjectRoot 'tools\ffmpeg');$env:PATH"
    & $Python -E -B (Join-Path $ProjectRoot 'scripts\launch_app.py') --prepare-only
    if ($LASTEXITCODE -ne 0) { throw 'Portable runtime initialization failed.' }
}
$LogDir = Join-Path $ProjectRoot 'logs'
$RunStamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$PipelineLog = Join-Path $LogDir "pipeline_$RunStamp.log"
$StepRunner = Join-Path $ProjectRoot 'scripts\run_step.py'

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Isolated environment interpreter not found: $Python. Run the installation steps in README.md first."
}
if (-not (Test-Path -LiteralPath $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir | Out-Null
}

$ResolvedInput = $null
if ($InputFile) {
    $ResolvedInput = (Resolve-Path -LiteralPath $InputFile).Path
} else {
    $inputDir = Join-Path $ProjectRoot 'input'
    if (Test-Path -LiteralPath $inputDir -PathType Container) {
        $latest = Get-ChildItem -LiteralPath $inputDir -File |
            Where-Object { $_.Extension -in '.ogg', '.wav', '.flac', '.mp3', '.m4a' } |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1
        if ($latest) { $ResolvedInput = $latest.FullName }
    }
    if (-not $ResolvedInput) {
        throw 'No input audio found. Put an audio file in input/ or specify -InputFile.'
    }
}

function Invoke-PythonStep {
    param(
        [string]$Name,
        [string[]]$ScriptArguments,
        [string]$StageLogName
    )
    $stageLog = Join-Path $LogDir $StageLogName
    Write-Host ""
    Write-Host ("=" * 78)
    Write-Host "STEP: $Name"
    Write-Host ("=" * 78)
    # Windows PowerShell 5.1 turns native stderr into ErrorRecords. With
    # ErrorActionPreference=Stop that can abort a healthy child process as soon
    # as a progress bar writes to stderr, so relax it only around the child.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        # -E ignores the pre-existing PYTHONPATH (a Python 3.8 user-site path on
        # this machine) without changing it. run_step.py merges stderr so tqdm
        # and third-party log handlers do not abort the pipeline.
        $runnerArguments = @($StepRunner, '--') + $ScriptArguments
        & $Python -E -B -u @runnerArguments 2>&1 |
            Tee-Object -FilePath $stageLog |
            Tee-Object -FilePath $PipelineLog -Append
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($exitCode -ne 0) {
        throw "$Name failed with exit code $exitCode. See $stageLog and $PipelineLog"
    }
}

$Invariant = [System.Globalization.CultureInfo]::InvariantCulture
$StepText = $StepSeconds.ToString($Invariant)

$environmentArguments = @((Join-Path $ProjectRoot 'scripts\check_environment.py'), '--input', $ResolvedInput)
if ($SkipDownload) { $environmentArguments += '--require-model' }
Invoke-PythonStep -Name 'Environment check' -ScriptArguments $environmentArguments -StageLogName '10_pipeline_environment.log'

if (-not $SkipDownload) {
    Invoke-PythonStep -Name 'Model download / checksum verification' -ScriptArguments @(
        (Join-Path $ProjectRoot 'scripts\download_model.py')
    ) -StageLogName '11_pipeline_model.log'
}

$decodeArguments = @((Join-Path $ProjectRoot 'scripts\test_decode.py'))
if ($ResolvedInput) { $decodeArguments += @('--input', $ResolvedInput) }
Invoke-PythonStep -Name 'Audio decode test' -ScriptArguments $decodeArguments -StageLogName '12_pipeline_decode.log'

$separateArguments = @(
    (Join-Path $ProjectRoot 'scripts\separate_bs_roformer.py'),
    '--step-seconds', $StepText
)
if ($ResolvedInput) { $separateArguments += @('--input', $ResolvedInput) }
Invoke-PythonStep -Name 'BS-RoFormer separation' -ScriptArguments $separateArguments -StageLogName '13_pipeline_separation.log'

Invoke-PythonStep -Name 'Verify WAV outputs and GPU evidence' -ScriptArguments @(
    (Join-Path $ProjectRoot 'scripts\verify_outputs.py')
) -StageLogName '14_pipeline_verification.log'

$LatestRunFile = Join-Path $ProjectRoot 'output\LATEST_RUN.txt'
$RunDirectory = if (Test-Path -LiteralPath $LatestRunFile) {
    (Get-Content -LiteralPath $LatestRunFile -Encoding UTF8 | Select-Object -First 1).Trim()
} else {
    '<unknown>'
}

Write-Host ""
Write-Host ("=" * 78)
Write-Host "PIPELINE PASS"
Write-Host ("=" * 78)
Write-Host "Run directory : $RunDirectory"
Write-Host "Vocals        : $(Join-Path $RunDirectory 'vocals.wav')"
Write-Host "Instrumental  : $(Join-Path $RunDirectory 'instrumental.wav')"
Write-Host "Pipeline log  : $PipelineLog"
