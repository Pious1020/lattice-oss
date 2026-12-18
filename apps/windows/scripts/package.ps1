[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string] $Executable,

    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string] $OutputDirectory,

    [string] $CommitSha
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$windowsRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $windowsRoot)
$packageSources = Join-Path $windowsRoot 'package'
$manifestPath = Join-Path $windowsRoot 'Cargo.toml'
$resolvedExecutable = (Resolve-Path -LiteralPath $Executable -ErrorAction Stop).Path

if (-not (Test-Path -LiteralPath $resolvedExecutable -PathType Leaf)) {
    throw "release executable is missing: $resolvedExecutable"
}
if ([System.IO.Path]::GetExtension($resolvedExecutable) -ne '.exe') {
    throw "release executable must have an .exe suffix: $resolvedExecutable"
}

$resolvedOutput = [System.IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $resolvedOutput) {
    if (-not (Test-Path -LiteralPath $resolvedOutput -PathType Container)) {
        throw "package output is not a directory: $resolvedOutput"
    }
    if (@(Get-ChildItem -LiteralPath $resolvedOutput -Force).Count -ne 0) {
        throw "package output must be absent or empty: $resolvedOutput"
    }
} else {
    $null = New-Item -ItemType Directory -Path $resolvedOutput
}

$metadataJson = & cargo metadata `
    --manifest-path $manifestPath `
    --no-deps `
    --format-version 1 `
    --locked
if ($LASTEXITCODE -ne 0) {
    throw 'cargo metadata failed while resolving the Windows package version'
}
$metadata = ($metadataJson -join [Environment]::NewLine) | ConvertFrom-Json
$windowsPackages = @($metadata.packages | Where-Object { $_.name -eq 'lattice-windows' })
if ($windowsPackages.Count -ne 1) {
    throw "expected exactly one lattice-windows package, found $($windowsPackages.Count)"
}
$version = [string] $windowsPackages[0].version

if ([string]::IsNullOrWhiteSpace($CommitSha)) {
    $CommitSha = (& git -C $repositoryRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw 'git rev-parse failed while resolving the package commit'
    }
}
$CommitSha = $CommitSha.ToLowerInvariant()
if ($CommitSha -notmatch '^(?:[0-9a-f]{40}|[0-9a-f]{64})$') {
    throw 'CommitSha must be a complete 40- or 64-character hexadecimal object ID'
}

$sources = [ordered] @{
    'lattice-windows.exe' = $resolvedExecutable
    'LICENSE' = Join-Path $repositoryRoot 'LICENSE'
    'NOTICE' = Join-Path $repositoryRoot 'NOTICE'
    'THIRD_PARTY_NOTICES.md' = Join-Path $repositoryRoot 'THIRD_PARTY_NOTICES.md'
    'README.txt' = Join-Path $packageSources 'README.txt'
    'PREREQUISITES.txt' = Join-Path $packageSources 'PREREQUISITES.txt'
    'Launch-Lattice.cmd' = Join-Path $packageSources 'Launch-Lattice.cmd'
    'TESTING.md' = Join-Path $windowsRoot 'TESTING.md'
}

foreach ($entry in $sources.GetEnumerator()) {
    if (-not (Test-Path -LiteralPath $entry.Value -PathType Leaf)) {
        throw "required package input is missing: $($entry.Value)"
    }
}
foreach ($entry in $sources.GetEnumerator()) {
    Copy-Item -LiteralPath $entry.Value -Destination (Join-Path $resolvedOutput $entry.Key)
}

$versionLines = @(
    'package=lattice-windows'
    "version=$version"
    "commit=$CommitSha"
    'target=x86_64-pc-windows-msvc'
    'profile=release'
    'kind=internal-development'
)
Set-Content `
    -LiteralPath (Join-Path $resolvedOutput 'VERSION.txt') `
    -Value $versionLines `
    -Encoding utf8NoBOM

Write-Host "Assembled lattice-windows $version ($CommitSha) at $resolvedOutput"
