[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string] $PackageDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$windowsRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$repositoryRoot = Split-Path -Parent (Split-Path -Parent $windowsRoot)
$packageSources = Join-Path $windowsRoot 'package'
$manifestPath = Join-Path $windowsRoot 'Cargo.toml'
$resolvedPackage = (Resolve-Path -LiteralPath $PackageDirectory -ErrorAction Stop).Path

if (-not (Test-Path -LiteralPath $resolvedPackage -PathType Container)) {
    throw "package directory is missing: $resolvedPackage"
}

$expectedNames = @(
    'LICENSE'
    'Launch-Lattice.cmd'
    'NOTICE'
    'PREREQUISITES.txt'
    'README.txt'
    'TESTING.md'
    'THIRD_PARTY_NOTICES.md'
    'VERSION.txt'
    'lattice-windows.exe'
)
$children = @(Get-ChildItem -LiteralPath $resolvedPackage -Force)
$actualNames = @($children | ForEach-Object { $_.Name })
$missing = @($expectedNames | Where-Object { $_ -cnotin $actualNames })
$unexpected = @($actualNames | Where-Object { $_ -cnotin $expectedNames })
if ($missing.Count -ne 0 -or $unexpected.Count -ne 0) {
    throw "invalid package contents; missing=[$($missing -join ', ')]; unexpected=[$($unexpected -join ', ')]"
}
foreach ($child in $children) {
    if ($child.PSIsContainer) {
        throw "package entries must all be files: $($child.Name)"
    }
    if ($child.Length -eq 0) {
        throw "package file is empty: $($child.Name)"
    }
}

$immutableSources = [ordered] @{
    'LICENSE' = Join-Path $repositoryRoot 'LICENSE'
    'NOTICE' = Join-Path $repositoryRoot 'NOTICE'
    'THIRD_PARTY_NOTICES.md' = Join-Path $repositoryRoot 'THIRD_PARTY_NOTICES.md'
    'README.txt' = Join-Path $packageSources 'README.txt'
    'PREREQUISITES.txt' = Join-Path $packageSources 'PREREQUISITES.txt'
    'Launch-Lattice.cmd' = Join-Path $packageSources 'Launch-Lattice.cmd'
    'TESTING.md' = Join-Path $windowsRoot 'TESTING.md'
}
foreach ($entry in $immutableSources.GetEnumerator()) {
    $packagedPath = Join-Path $resolvedPackage $entry.Key
    $sourceHash = (Get-FileHash -LiteralPath $entry.Value -Algorithm SHA256).Hash
    $packageHash = (Get-FileHash -LiteralPath $packagedPath -Algorithm SHA256).Hash
    if ($sourceHash -ne $packageHash) {
        throw "packaged file differs from its source: $($entry.Key)"
    }
}

$executablePath = Join-Path $resolvedPackage 'lattice-windows.exe'
$stream = [System.IO.File]::OpenRead($executablePath)
$reader = [System.IO.BinaryReader]::new($stream)
try {
    if ($stream.Length -lt 64 -or $reader.ReadUInt16() -ne 0x5a4d) {
        throw 'lattice-windows.exe is not a Portable Executable (missing MZ header)'
    }
    $stream.Position = 0x3c
    $peOffset = $reader.ReadUInt32()
    if ($peOffset -gt ($stream.Length - 6)) {
        throw 'lattice-windows.exe has an invalid PE header offset'
    }
    $stream.Position = $peOffset
    if ($reader.ReadUInt32() -ne 0x00004550) {
        throw 'lattice-windows.exe is not a Portable Executable (missing PE signature)'
    }
    if ($reader.ReadUInt16() -ne 0x8664) {
        throw 'lattice-windows.exe is not an x64 executable'
    }
} finally {
    $reader.Dispose()
}

$metadataJson = & cargo metadata `
    --manifest-path $manifestPath `
    --no-deps `
    --format-version 1 `
    --locked
if ($LASTEXITCODE -ne 0) {
    throw 'cargo metadata failed while validating the Windows package version'
}
$metadata = ($metadataJson -join [Environment]::NewLine) | ConvertFrom-Json
$windowsPackage = @($metadata.packages | Where-Object { $_.name -eq 'lattice-windows' })
if ($windowsPackage.Count -ne 1) {
    throw "expected exactly one lattice-windows package, found $($windowsPackage.Count)"
}

$versionValues = @{}
foreach ($line in Get-Content -LiteralPath (Join-Path $resolvedPackage 'VERSION.txt')) {
    if ($line -notmatch '^([^=]+)=(.*)$') {
        throw "invalid VERSION.txt line: $line"
    }
    if ($versionValues.ContainsKey($Matches[1])) {
        throw "duplicate VERSION.txt key: $($Matches[1])"
    }
    $versionValues[$Matches[1]] = $Matches[2]
}
$expectedVersionKeys = @('package', 'version', 'commit', 'target', 'profile', 'kind')
$unexpectedVersionKeys = @($versionValues.Keys | Where-Object { $_ -cnotin $expectedVersionKeys })
$missingVersionKeys = @($expectedVersionKeys | Where-Object { -not $versionValues.ContainsKey($_) })
if ($unexpectedVersionKeys.Count -ne 0 -or $missingVersionKeys.Count -ne 0) {
    throw "invalid VERSION.txt keys; missing=[$($missingVersionKeys -join ', ')]; unexpected=[$($unexpectedVersionKeys -join ', ')]"
}
$expectedVersion = [string] $windowsPackage[0].version
if ($versionValues['package'] -ne 'lattice-windows') {
    throw 'VERSION.txt package must be lattice-windows'
}
if ($versionValues['version'] -ne $expectedVersion) {
    throw 'VERSION.txt version does not match apps/windows/Cargo.toml'
}
if ($versionValues['commit'] -notmatch '^(?:[0-9a-f]{40}|[0-9a-f]{64})$') {
    throw 'VERSION.txt commit is not a complete Git object ID'
}
if ($versionValues['target'] -ne 'x86_64-pc-windows-msvc') {
    throw 'VERSION.txt target must be x86_64-pc-windows-msvc'
}
if (
    $versionValues['profile'] -ne 'release' -or
    $versionValues['kind'] -ne 'internal-development'
) {
    throw 'VERSION.txt must identify an internal release-profile developer build'
}

Write-Host "Validated exact lattice-windows developer package at $resolvedPackage"
