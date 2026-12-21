<#
.SYNOPSIS
  Deploys finOps to an Azure Web App for Containers (image built in Azure Container Registry,
  so Docker is NOT needed on this machine). Uses a managed identity: no Azure client secret.

.DESCRIPTION
  Creates (idempotently where Azure allows): resource group, container registry, Linux App Service
  plan, web app with a system-assigned identity, role assignments, and app settings.
  Costs money: a Basic ACR (~$5/mo) and a B1 plan (~$13/mo). Re-run to deploy a new image.
  Requires: Azure CLI, `az login`, and Owner/User Access Administrator on the cost subscription
  (to grant the app Reader + Cost Management Reader).

.EXAMPLE
  .\deploy\azure-webapp.ps1 -SubscriptionId <cost-subscription-guid> -AppName finops-acme `
      -AdminPassword (Read-Host -AsSecureString) -AnthropicApiKey (Read-Host -AsSecureString)

.NOTES
  Not yet tested end to end - run it against a throwaway resource group first.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $SubscriptionId,      # subscription whose costs are analysed (and where this is deployed)
    [Parameter(Mandatory)] [ValidatePattern('^[a-z0-9-]{2,40}$')] [string] $AppName,   # globally unique -> https://<AppName>.azurewebsites.net
    [Parameter(Mandatory)] [securestring] $AdminPassword, # HTTP Basic password for the dashboard/API
    [securestring] $AnthropicApiKey,                      # optional: enables the cost agent
    [string] $ResourceGroup = "rg-finops",
    [string] $Location = "centralindia",
    [string] $Sku = "B1",
    [string] $AdminUser = "finops",
    [string] $VerticalTag = "vertical",
    [string] $TenantTag = "tenant",
    [string] $ScheduleUtc = "08:30"
)
$ErrorActionPreference = "Stop"

function Invoke-Az {
    & az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed (exit $LASTEXITCODE)" }
}
function ConvertTo-Plain([securestring] $s) { [System.Net.NetworkCredential]::new("", $s).Password }

$root = Split-Path $PSScriptRoot -Parent
$acr = ($AppName -replace '[^a-z0-9]', '') + "acr"
$plan = "$AppName-plan"
$tag = Get-Date -Format "yyyyMMddHHmmss"
$image = "finops:$tag"

Invoke-Az account set --subscription $SubscriptionId
Invoke-Az group create -n $ResourceGroup -l $Location --output none

Write-Host "Container registry $acr (builds the image in Azure)..."
Invoke-Az acr create -g $ResourceGroup -n $acr --sku Basic --admin-enabled false --output none
Invoke-Az acr build -r $acr -t $image $root

Write-Host "App Service plan + web app..."
Invoke-Az appservice plan create -g $ResourceGroup -n $plan --is-linux --sku $Sku --number-of-workers 1 --output none
Invoke-Az webapp create -g $ResourceGroup -p $plan -n $AppName `
    --container-image-name "$acr.azurecr.io/$image" --container-registry-url "https://$acr.azurecr.io" `
    --assign-identity "[system]" --acr-use-identity --acr-identity "[system]" --output none

$principal = (& az webapp identity show -g $ResourceGroup -n $AppName --query principalId -o tsv)
$acrId = (& az acr show -n $acr --query id -o tsv)
Write-Host "Granting the app's identity: AcrPull, Reader, Cost Management Reader..."
Invoke-Az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal --role AcrPull --scope $acrId --output none
foreach ($role in "Reader", "Cost Management Reader") {
    Invoke-Az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal `
        --role $role --scope "/subscriptions/$SubscriptionId" --output none
}

$settings = @(
    "WEBSITES_PORT=8000", "WEBSITES_ENABLE_APP_SERVICE_STORAGE=true",   # /home persists across restarts
    "APP_ENV=production", "SCHEDULER_ENABLED=true", "SCHEDULE_UTC=$ScheduleUtc",
    "DB_PATH=/home/data/finops.db", "BACKUP_DIR=/home/data/backups",
    "APP_USERNAME=$AdminUser", "APP_PASSWORD=$(ConvertTo-Plain $AdminPassword)",
    "AZURE_SUBSCRIPTION_IDS=$SubscriptionId",
    "TAG_VERTICAL=$VerticalTag", "TAG_TENANT=$TenantTag"
)
if ($AnthropicApiKey) { $settings += "ANTHROPIC_API_KEY=$(ConvertTo-Plain $AnthropicApiKey)" }
Invoke-Az webapp config appsettings set -g $ResourceGroup -n $AppName --settings @settings --output none

Invoke-Az webapp config set -g $ResourceGroup -n $AppName --always-on true --http20-enabled true `
    --min-tls-version 1.2 --ftps-state Disabled --generic-configurations '{"healthCheckPath":"/healthz"}' --output none
Invoke-Az webapp update -g $ResourceGroup -n $AppName --https-only true --output none
Invoke-Az webapp restart -g $ResourceGroup -n $AppName

Write-Host ""
Write-Host "Deployed: https://$AppName.azurewebsites.net   (user '$AdminUser')" -ForegroundColor Green
Write-Host "First start backfills the last 35 days automatically. Role assignments can take a few minutes to apply;"
Write-Host "if the first pull fails, wait and run: az webapp restart -g $ResourceGroup -n $AppName"
Write-Host "Keep ONE instance: the daily ingest runs inside the app, so scaling out would duplicate it."
