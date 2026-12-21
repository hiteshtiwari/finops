Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force logs | Out-Null
$log = "logs\ingest-$(Get-Date -Format yyyy-MM-dd).log"
"=== $(Get-Date -Format s) ===" | Out-File $log -Append -Encoding utf8

# Python logs to stderr. In Windows PowerShell 5.1 a native command's stderr becomes an ErrorRecord, which
# aborts the script under $ErrorActionPreference = "Stop" - so keep "Continue" and judge success by exit code.
$ErrorActionPreference = "Continue"
& .\.venv\Scripts\python.exe -m finops.cli daily 2>&1 | ForEach-Object { "$_" } | Out-File $log -Append -Encoding utf8
$code = $LASTEXITCODE
"exit code $code" | Out-File $log -Append -Encoding utf8
exit $code
