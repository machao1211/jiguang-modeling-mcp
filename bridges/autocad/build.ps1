#Requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $ReferenceRoot,
    [Parameter(Mandatory)] [string] $Destination
)

$ErrorActionPreference = 'Stop'
$refs = (Resolve-Path -LiteralPath $ReferenceRoot).Path
$out = [IO.Path]::GetFullPath($Destination)
if (Test-Path -LiteralPath $out) {
    throw "请选择新输出目录，避免覆盖已有 AutoCAD 插件。$out"
}
$source = Join-Path $PSScriptRoot 'Bridge.cs'
$csc = Join-Path $env:SystemRoot 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
$modernCsc = Join-Path $refs 'microsoft.net.compilers.toolset.4.11.0/tasks/netcore/bincore/csc.dll'
$modernFramework = @(Get-ChildItem -LiteralPath "$refs/microsoft.netcore.app.ref.8.0.11/ref/net8.0" -Filter '*.dll' -File)
$drawing = Join-Path $refs 'microsoft.windowsdesktop.app.ref.8.0.11/ref/net8.0/System.Drawing.Common.dll'

$stage = Join-Path (Split-Path -Parent $out) ('.jg-autocad-build-' + [Guid]::NewGuid().ToString('N'))
New-Item -Path $stage -ItemType Directory | Out-Null
foreach ($item in @(@('r23.1', '23.1.0', 'net47'), @('r24', '24.0.0', 'net47'), @('r25.0', '25.0.0', 'net8.0'), @('r25.1', '25.1.0', 'net8.0'))) {
    $series, $version, $tfm = $item
    $dir = Join-Path $stage "Contents/$series"
    New-Item -Path $dir -ItemType Directory | Out-Null
    $api = @(
        "$refs/autocad.net.$version/lib/$tfm/AcMgd.dll",
        "$refs/autocad.net.core.$version/lib/$tfm/AcCoreMgd.dll",
        "$refs/autocad.net.model.$version/lib/$tfm/AcDbMgd.dll"
    )
    foreach ($assembly in $api) { Get-Item -LiteralPath $assembly | Out-Null }
    $arguments = @('/nologo', '/target:library', '/utf8output', '/optimize+', '/codepage:65001',
        "/out:$dir/JiguangCadBridge.dll") + @($api | ForEach-Object { "/reference:$_" })
    if ($tfm -eq 'net47') {
        & $csc @arguments /reference:System.Web.Extensions.dll /reference:System.Drawing.dll $source
    } else {
        $frameworkReferences = @($modernFramework.FullName + @($drawing) | ForEach-Object { "/reference:$_" })
        & dotnet $modernCsc @arguments @frameworkReferences /nostdlib+ /deterministic+ /define:NET8_0 $source
    }
    if ($LASTEXITCODE) { throw "AutoCAD $series 插件编译失败，构建目录为 $stage" }
}
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'PackageContents.xml') -Destination $stage
[IO.Directory]::Move($stage, $out)
Write-Output $out
