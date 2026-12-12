# Build from this checkout on Windows x64. No machine-wide tools are installed.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $out = Join-Path $root "windows-output"
    New-Item -Type Directory -Path $out -Force | Out-Null
    python -B -m windows.mobile_bundle "$out"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build or bundle verification failed: $LASTEXITCODE" }
    $iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($env:DOT_INNO_COMPILER) { $compiler = $env:DOT_INNO_COMPILER } elseif ($iscc) { $compiler = $iscc.Source } else {
        $compiler = Join-Path "${env:ProgramFiles(x86)}" "Inno Setup 6/ISCC.exe"
    }
    if (!(Test-Path $compiler)) { throw "Inno Setup 6 compiler not found" }
    & $compiler "$PSScriptRoot/Dottttt.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed: $LASTEXITCODE" }
    Get-FileHash "$out/Dottttt-Setup-x64.exe" -Algorithm SHA256
} finally {
    Pop-Location
}
