<#
.SYNOPSIS
  Builds a zip for Azure Web App *code* deployment (Linux, Python runtime - no Docker/ACR).
  Output: deploy\finops-webapp.zip  (backend code + requirements.txt + the built dashboard in static/)

.EXAMPLE
  .\deploy\package-webapp-zip.ps1
  az webapp deploy -g rg-finops -n <app> --src-path deploy\finops-webapp.zip --type zip
  # see docs\DEPLOYMENT.md for creating the web app and its settings
#>
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("finops-pkg-" + [guid]::NewGuid().ToString("N"))
$zip = Join-Path $PSScriptRoot "finops-webapp.zip"

Push-Location (Join-Path $root "frontend")
try {
    if (-not (Test-Path node_modules)) { & npm.cmd ci; if ($LASTEXITCODE) { throw "npm ci failed" } }
    & npm.cmd run build
    if ($LASTEXITCODE) { throw "frontend build failed" }
} finally { Pop-Location }

New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item (Join-Path $root "backend\finops") (Join-Path $stage "finops") -Recurse
Copy-Item (Join-Path $root "backend\requirements.txt") $stage
Copy-Item (Join-Path $root "frontend\dist") (Join-Path $stage "static") -Recurse
Get-ChildItem $stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

if (Test-Path $zip) { Remove-Item $zip }
# Write entries ourselves with "/" separators. Compress-Archive and CreateFromDirectory in Windows
# PowerShell 5.1 emit backslash paths, which Linux extracts as files literally named "finops\api.py".
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::Open($zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    $base = (Resolve-Path $stage).Path.TrimEnd('\') + '\'
    foreach ($f in Get-ChildItem $stage -Recurse -File) {
        $entry = $f.FullName.Substring($base.Length).Replace('\', '/')
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $archive, $f.FullName, $entry, [System.IO.Compression.CompressionLevel]::Optimal)
    }
} finally { $archive.Dispose() }
Remove-Item $stage -Recurse -Force
"{0}  ({1:N1} MB)" -f $zip, ((Get-Item $zip).Length / 1MB)
