param(
    [string]$ScriptPath = "scripts\live\preview_dataset_stage.py",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ScriptArgs
)

$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path

if ([System.IO.Path]::IsPathRooted($ScriptPath)) {
    $resolvedScript = (Resolve-Path -LiteralPath $ScriptPath).Path
} else {
    $resolvedScript = (Resolve-Path -LiteralPath (Join-Path $projectRoot $ScriptPath)).Path
}

if (-not $resolvedScript.StartsWith($projectRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to run live script outside project: $resolvedScript"
}

$liveDir = Join-Path $projectRoot ".sdg_live"
New-Item -ItemType Directory -Force -Path $liveDir | Out-Null

$command = [ordered]@{
    id = (Get-Date).ToString("o")
    script = $resolvedScript
    args = @($ScriptArgs)
}

$commandPath = Join-Path $liveDir "command.json"
$command | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $commandPath -Encoding UTF8

Write-Host "Triggered SDG live script: $resolvedScript"
Write-Host "Command file: $commandPath"
