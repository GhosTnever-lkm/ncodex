<#
.SYNOPSIS
  Builds single-file Windows installer dist\Ncodex-Setup-<version>-x64.exe
  bundling embedded Python 3.12 + clean Ncodex app + Rust binaries.
#>
param(
  [string]$Version = "",
  [string]$PythonEmbedVersion = "3.12.9",
  [switch]$SkipRustBuild,
  [switch]$Offline,
  [string]$SignCertThumbprint = "",
  [string]$SignTimestampUrl = "http://timestamp.digicert.com"
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$CoreFile = Join-Path $Root "app\core\platform_config.py"
$CoreRaw = [IO.File]::ReadAllText($CoreFile)
$CoreVersion = [regex]::Match($CoreRaw, '(?m)^VERSION\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"').Groups[1].Value
if (-not $CoreVersion) { throw "Version not found in platform_config.py" }
if (-not $Version) { $Version = $CoreVersion }
if ($Version -ne $CoreVersion) { throw "Requested version $Version != Python version $CoreVersion" }
foreach ($manifest in @("desktop\Cargo.toml", "overlay\Cargo.toml")) {
  $v = [regex]::Match([IO.File]::ReadAllText((Join-Path $Root $manifest)), '(?m)^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"').Groups[1].Value
  if ($v -ne $Version) { throw "Version mismatch in $manifest" }
}
$BuildDir = Join-Path $Root "build"
$VendorDir = Join-Path $BuildDir "vendor"
$StageDir = Join-Path $BuildDir "stage-win"
$DistDir = Join-Path $Root "dist"

New-Item -ItemType Directory -Force -Path $VendorDir, $DistDir | Out-Null

# 1. Locate Inno Setup 6 ISCC.exe
$IsccCandidates = @(
  "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
  "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$Iscc = $IsccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) {
  $cmd = Get-Command iscc -ErrorAction SilentlyContinue
  if ($cmd) { $Iscc = $cmd.Source }
}
if (-not $Iscc) {
  throw "Inno Setup 6 (ISCC.exe) not found. Install via: winget install JRSoftware.InnoSetup"
}
Write-Host "==> Using ISCC: $Iscc"

# 2. Ensure Rust MSVC release binaries exist
$DesktopExe = Join-Path $Root "desktop\target\release\ncodex-app.exe"
$OverlayExe = Join-Path $Root "overlay\target\release\ncodex-overlay.exe"
if (-not $SkipRustBuild -or -not (Test-Path $DesktopExe) -or -not (Test-Path $OverlayExe)) {
  Write-Host "==> Building Rust release binaries (MSVC)..."
  $CargoFlags = @("build", "--release", "--locked")
  if ($Offline) { $CargoFlags += "--offline" }
  $tc = (rustup toolchain list) | Select-String "x86_64-pc-windows-msvc" | Select-Object -First 1
  if ($tc) {
    $tcName = ($tc.ToString().Trim() -split "\s+")[0]
    Push-Location (Join-Path $Root "desktop"); & cargo "+$tcName" @CargoFlags; if ($LASTEXITCODE -ne 0) { Pop-Location; throw "desktop build failed" }; Pop-Location
    Push-Location (Join-Path $Root "overlay"); & cargo "+$tcName" @CargoFlags; if ($LASTEXITCODE -ne 0) { Pop-Location; throw "overlay build failed" }; Pop-Location
  } else {
    Push-Location (Join-Path $Root "desktop"); & cargo @CargoFlags; if ($LASTEXITCODE -ne 0) { Pop-Location; throw "desktop build failed" }; Pop-Location
    Push-Location (Join-Path $Root "overlay"); & cargo @CargoFlags; if ($LASTEXITCODE -ne 0) { Pop-Location; throw "overlay build failed" }; Pop-Location
  }
}

# 3. Download & cache official Python 3.12 embeddable zip
$PyZipName = "python-$PythonEmbedVersion-embed-amd64.zip"
$PyZipPath = Join-Path $VendorDir $PyZipName
$PyUrl = "https://www.python.org/ftp/python/$PythonEmbedVersion/$PyZipName"
if (-not (Test-Path $PyZipPath)) {
  if ($Offline) { throw "Offline build requires cached $PyZipName" }
  Write-Host "==> Downloading $PyUrl ..."
  Invoke-WebRequest -Uri $PyUrl -OutFile $PyZipPath -UseBasicParsing
}
$PyHash = (Get-FileHash -Algorithm SHA256 $PyZipPath).Hash
Write-Host "==> Python embed SHA256: $PyHash"

# 4. Prepare clean staging directory (NEVER copies data/, plugins/, ui_key, logs, backups)
Write-Host "==> Staging clean release payload in $StageDir ..."
if (Test-Path -LiteralPath $StageDir) {
  $expected = [IO.Path]::GetFullPath((Join-Path $Root "build\stage-win"))
  $resolved = (Resolve-Path -LiteralPath $StageDir).Path
  if ($resolved -ne $expected -or ((Get-Item -LiteralPath $resolved).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw "Unexpected stage directory, refusing to remove"
  }
  Remove-Item -LiteralPath $resolved -Recurse -Force
}
New-Item -ItemType Directory -Force -Path "$StageDir\app\bin", "$StageDir\python" | Out-Null

# Extract embedded Python
Expand-Archive -Path $PyZipPath -DestinationPath "$StageDir\python" -Force
$PthFile = Get-ChildItem "$StageDir\python" -Filter "python*._pth" | Select-Object -First 1
if ($PthFile) {
  $pth = Get-Content $PthFile.FullName -Raw
  $pth = $pth -replace "#import site", "import site"
  if ($pth -notmatch "\.\./app") {
    $pth = $pth.TrimEnd() + "`r`n..\app`r`n"
  }
  [System.IO.File]::WriteAllText($PthFile.FullName, $pth, (New-Object System.Text.UTF8Encoding($false)))
}

# Copy clean app files using robocopy exclusions
$AppSrc = Join-Path $Root "app"
$AppDst = Join-Path $StageDir "app"
& robocopy $AppSrc $AppDst /E /XD __pycache__ bin data plugins /XF *.pyc *.pyo *.log /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }

Copy-Item $DesktopExe "$StageDir\app\bin\ncodex-app.exe" -Force
Copy-Item $OverlayExe "$StageDir\app\bin\ncodex-overlay.exe" -Force

# Relative CLI shim (zero hardcoded paths!)
$CmdShim = "@echo off`r`n`"%~dp0..\..\python\python.exe`" -B `"%~dp0..\ncodex.py`" %*`r`n"
[System.IO.File]::WriteAllText("$StageDir\app\bin\ncodex.cmd", $CmdShim, [System.Text.Encoding]::ASCII)

# Root docs & license
foreach ($f in @("LICENSE", "README.md", "README.ru.md", "CHANGELOG.md", "SECURITY.md")) {
  $fp = Join-Path $Root $f
  if (Test-Path $fp) { Copy-Item $fp "$StageDir\$f" -Force }
}
$DocsSrc = Join-Path $Root "docs"
if (Test-Path $DocsSrc) {
  New-Item -ItemType Directory -Force -Path "$StageDir\docs" | Out-Null
  & robocopy $DocsSrc "$StageDir\docs" /E /NFL /NDL /NJH /NJS /NP | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "docs robocopy failed with exit code $LASTEXITCODE" }
}

# 5. Smoke-test bundled embedded Python + staged ncodex.py
Write-Host "==> Smoke-testing bundled embedded Python..."
$SmokeDir = Join-Path $BuildDir ("smoke-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $SmokeDir -Force | Out-Null
$OldConfig = $env:NCODEX_CONFIG
$OldState = $env:NCODEX_STATE
$OldByte = $env:PYTHONDONTWRITEBYTECODE
try {
  $env:NCODEX_CONFIG = Join-Path $SmokeDir "config.json"
  $env:NCODEX_STATE = Join-Path $SmokeDir "state"
  $env:PYTHONDONTWRITEBYTECODE = "1"
  $HelpOut = & "$StageDir\python\python.exe" -B "$StageDir\app\ncodex.py" --help 2>&1
  if ($LASTEXITCODE -ne 0) {
    throw "Bundled Python smoke test failed:`n$HelpOut"
  }
} finally {
  $env:NCODEX_CONFIG = $OldConfig
  $env:NCODEX_STATE = $OldState
  $env:PYTHONDONTWRITEBYTECODE = $OldByte
}

# 6. Verify zero secrets / data files in staging
$Forbidden = Get-ChildItem $StageDir -Recurse -Force | Where-Object {
  $_.Name -in @("ui_key", "config.json", "mcp_servers.json", "swarm_state.json", "swarm_archive.json")
}
if ($Forbidden) {
  throw "Forbidden runtime files detected in staging: $($Forbidden.FullName -join ', ')"
}

# 7. Compile Inno Setup single-file installer
Write-Host "==> Compiling Inno Setup installer..."
$IssPath = Join-Path $Root "installer\ncodex.iss"
& $Iscc "/DMyAppVersion=$Version" "/DStageDir=$StageDir" "/DOutputDir=$DistDir" $IssPath
if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }

$OutExe = Join-Path $DistDir "Ncodex-Setup-$Version-x64.exe"
if ($SignCertThumbprint) {
  $SignTool = Get-Command signtool -ErrorAction SilentlyContinue
  if (-not $SignTool) {
    $SignToolPath = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter "signtool.exe" -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match "\\x64\\" } | Sort-Object FullName -Descending | Select-Object -First 1
    if ($SignToolPath) { $SignTool = $SignToolPath.FullName }
  } else {
    $SignTool = $SignTool.Source
  }
  if (-not $SignTool) { throw "signtool.exe not found (install Windows SDK to sign executables)." }
  Write-Host "==> Signing $OutExe with certificate $SignCertThumbprint ..."
  & $SignTool sign /sha1 $SignCertThumbprint /fd SHA256 /tr $SignTimestampUrl /td SHA256 /v $OutExe
  if ($LASTEXITCODE -ne 0) { throw "signtool failed with exit code $LASTEXITCODE" }
}
$ExeInfo = Get-Item $OutExe
$Sha = (Get-FileHash -Algorithm SHA256 $OutExe).Hash.ToLower()
Write-Host "==> BUILT: $($ExeInfo.FullName) ($([math]::Round($ExeInfo.Length / 1MB, 2)) MB)"
Write-Host "==> SHA256: $Sha"
