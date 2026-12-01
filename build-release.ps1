param(
    [string]$Python = 'python',
    [string]$Output = (Join-Path $PSScriptRoot 'release')
)

$ErrorActionPreference = 'Stop'
$Output = [IO.Path]::GetFullPath($Output)
$name = 'WeChatStudyManager'
$bundle = Join-Path $Output $name
if (Test-Path -LiteralPath $bundle) {
    throw "Choose an output directory without an existing $name bundle."
}

Push-Location $PSScriptRoot
try {
    $version = & $Python -B -c 'import platform,sys; assert sys.platform == "win32" and platform.machine().upper() in ("AMD64", "X86_64") and sys.maxsize > 2**32 and sys.version_info[:2] in ((3,11),(3,12)); from config.settings import APP_VERSION; print(APP_VERSION)'
    if ($LASTEXITCODE -ne 0) { throw 'The build requires Windows x64 Python 3.11 or 3.12.' }
    $zip = Join-Path $Output "$name-$version-win-x64.zip"
    if (Test-Path -LiteralPath $zip) { throw "Choose an output directory without an existing release ZIP." }
    $work = Join-Path $Output 'build'
    [void][IO.Directory]::CreateDirectory($work)
    $spec = Join-Path $PSScriptRoot 'packaging/WeChatStudyManager.spec'
    & $Python -B -m PyInstaller --distpath $Output --workpath $work $spec
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
    Copy-Item -LiteralPath 'packaging/使用说明.md' -Destination $bundle
    Copy-Item -LiteralPath 'packaging/第三方组件.md' -Destination $bundle
    if (Test-Path -LiteralPath 'LICENSE' -PathType Leaf) {
        Copy-Item -LiteralPath 'LICENSE' -Destination $bundle
    }
    & $Python -B 'packaging/collect_notices.py' $bundle $zip
    if ($LASTEXITCODE -ne 0) { throw 'License collection or ZIP creation failed.' }
    $checksum = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    "$checksum  $([IO.Path]::GetFileName($zip))" | Set-Content -LiteralPath "$zip.sha256" -Encoding ascii
    Write-Output $zip
} finally {
    Pop-Location
}
