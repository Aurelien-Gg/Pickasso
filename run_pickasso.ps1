[CmdletBinding()]
param(
    [switch]$SetupOnly,
    [ValidateRange(1, 65535)]
    [int]$Port = 8787,
    [string]$Workspace,
    [string]$WorkerPython,
    [string]$EtsamRepo
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

function Test-PickassoPython {
    param([string]$Executable, [switch]$WithDependencies)
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) { return $false }
    $code = "import sys, struct; assert sys.version_info >= (3, 11), 'Python 3.11 or newer is required'; assert struct.calcsize('P') == 8, '64-bit Python is required'"
    if ($WithDependencies) { $code += '; import numpy, scipy, skimage, mrcfile, PIL, tifffile' }
    try {
        & $Executable -c $code *> $null
        return $LASTEXITCODE -eq 0
    }
    catch { return $false }
}

function Find-PickassoPython {
    $candidates = @(
        @{ Name = 'py'; Arguments = @('-3') },
        @{ Name = 'py'; Arguments = @('-3.14') },
        @{ Name = 'py'; Arguments = @('-3.13') },
        @{ Name = 'py'; Arguments = @('-3.12') },
        @{ Name = 'py'; Arguments = @('-3.11') },
        @{ Name = 'python3'; Arguments = @() },
        @{ Name = 'python'; Arguments = @() }
    )
    foreach ($candidate in $candidates) {
        $command = Get-Command $candidate.Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $command) { continue }
        $arguments = @($candidate.Arguments) + @('-c', "import sys, struct; assert sys.version_info >= (3, 11) and struct.calcsize('P') == 8; print(sys.executable)")
        try {
            $output = @(& $command.Source @arguments 2>$null)
            if ($LASTEXITCODE -eq 0 -and $output.Count -gt 0) {
                $executable = [string]$output[-1]
                if (Test-PickassoPython $executable) { return $executable }
            }
        }
        catch { continue }
    }
    throw 'Install 64-bit Python 3.11 or newer with the Python launcher, then run Setup Pickasso.cmd again. Python downloads: https://www.python.org/downloads/windows/'
}

try {
    if ($env:OS -ne 'Windows_NT') { throw 'Use run_pickasso.sh on Linux, macOS, or WSL.' }
    Set-Location -LiteralPath $PSScriptRoot
    $environmentPath = Join-Path $PSScriptRoot '.venv-windows'
    $python = Join-Path $environmentPath 'Scripts\python.exe'
    $requirements = Join-Path $PSScriptRoot 'requirements.txt'
    $stamp = Join-Path $environmentPath '.pickasso-requirements.sha256'
    $requirementsHash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash

    if ($SetupOnly) {
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            $bootstrap = Find-PickassoPython
            Write-Host "Creating Pickasso's environment with $bootstrap"
            & $bootstrap -m venv --prompt Pickasso $environmentPath
            if ($LASTEXITCODE -ne 0) { throw 'Python could not create .venv-windows. Check that this folder is writable and the Python venv module is installed.' }
        }
        if (-not (Test-PickassoPython $python)) {
            throw 'The existing .venv-windows environment cannot run 64-bit Python 3.11 or newer. Rename that folder, then run Setup Pickasso.cmd again. Your workspace is stored separately.'
        }
        Write-Host 'Installing application dependencies into .venv-windows...'
        & $python -m pip --isolated install --require-virtualenv --disable-pip-version-check -r $requirements
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check your internet connection and the pip error above, then run Setup Pickasso.cmd again.' }
        if (-not (Test-PickassoPython $python -WithDependencies)) { throw 'The installed dependencies could not be imported. Review the setup output and run Setup Pickasso.cmd again.' }
        Set-Content -LiteralPath $stamp -Value $requirementsHash -Encoding ASCII
        Write-Host ''
        Write-Host 'Setup complete. Open Start Pickasso.cmd to launch Pickasso.'
        exit 0
    }

    $dependenciesReady = Test-PickassoPython $python -WithDependencies
    $requirementsCurrent = (Test-Path -LiteralPath $stamp) -and ((Get-Content -LiteralPath $stamp -Raw).Trim() -eq $requirementsHash)
    if (-not $dependenciesReady -or -not $requirementsCurrent) {
        Write-Host 'Preparing the local Pickasso environment...'
        & (Join-Path $PSScriptRoot 'Setup Pickasso.cmd') --no-pause
        if ($LASTEXITCODE -ne 0) { throw 'Automatic setup failed. Run Setup Pickasso.cmd to review the error.' }
        if (-not (Test-PickassoPython $python -WithDependencies)) { throw 'The Pickasso environment is still unavailable after setup.' }
    }

    $serverArguments = @('-m', 'pickasso', '--open', '--port', [string]$Port)
    if ($Workspace) { $serverArguments += @('--workspace', $Workspace) }
    if ($WorkerPython) { $serverArguments += @('--worker-python', $WorkerPython) }
    if ($EtsamRepo) { $serverArguments += @('--etsam-repo', $EtsamRepo) }
    & $python @serverArguments
    exit $LASTEXITCODE
}
catch {
    Write-Host ''
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
