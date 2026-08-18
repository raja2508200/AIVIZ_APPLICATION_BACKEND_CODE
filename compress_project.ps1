param(
    [Parameter(Mandatory = $true)]
    [string] $ProjectDir
)

$ErrorActionPreference = "Stop"

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$project = (Resolve-Path -LiteralPath $ProjectDir).Path.TrimEnd('\')
$projectName = Split-Path -Leaf $project
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$archiveName = "${projectName}_${timestamp}.zip"
$tempArchive = Join-Path $env:TEMP $archiveName
$finalArchive = Join-Path $project $archiveName

if (Test-Path -LiteralPath $tempArchive) {
    Remove-Item -LiteralPath $tempArchive -Force
}
if (Test-Path -LiteralPath $finalArchive) {
    Remove-Item -LiteralPath $finalArchive -Force
}

$excludedDirs = @(
    (Join-Path $project "venv"),
    (Join-Path $project "frontend\node_modules")
) | ForEach-Object { [System.IO.Path]::GetFullPath($_).TrimEnd('\') }

function Test-IsExcludedPath {
    param([string] $Path)

    $fullPath = [System.IO.Path]::GetFullPath($Path).TrimEnd('\')
    foreach ($excluded in $excludedDirs) {
        if ($fullPath.Equals($excluded, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
        if ($fullPath.StartsWith($excluded + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

Write-Host "Compressing `"$project`""
Write-Host "Excluding `"$($excludedDirs[0])`""
Write-Host "Excluding `"$($excludedDirs[1])`""
Write-Host ""

$zipMode = [System.IO.Compression.ZipArchiveMode]::Create
$compression = [System.IO.Compression.CompressionLevel]::Optimal
$fileStream = [System.IO.File]::Open($tempArchive, [System.IO.FileMode]::CreateNew)
$zip = $null
$count = 0

try {
    $zip = New-Object System.IO.Compression.ZipArchive($fileStream, $zipMode)

    Get-ChildItem -LiteralPath $project -Recurse -Force -File | ForEach-Object {
        if (Test-IsExcludedPath $_.FullName) {
            return
        }

        $relative = $_.FullName.Substring($project.Length).TrimStart('\')
        $entryName = ($projectName + "/" + ($relative -replace '\\', '/'))

        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $zip,
            $_.FullName,
            $entryName,
            $compression
        ) | Out-Null

        $count++
        if (($count % 500) -eq 0) {
            Write-Host "Compressed $count files..."
        }
    }
}
finally {
    if ($zip -ne $null) {
        $zip.Dispose()
    }
    $fileStream.Dispose()
}

Move-Item -LiteralPath $tempArchive -Destination $finalArchive -Force
Write-Host ""
Write-Host "Created: `"$finalArchive`""
Write-Host "Files compressed: $count"
