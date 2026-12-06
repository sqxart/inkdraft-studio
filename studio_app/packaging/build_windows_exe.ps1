[CmdletBinding()]
param([switch]$SkipFrontendBuild, [switch]$RequireClean)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$python = Join-Path $project '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = @(Get-Command python -CommandType Application -ErrorAction Stop)[0].Source
}

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with code $LASTEXITCODE" }
}

$hasGit = Test-Path -LiteralPath (Join-Path $project '.git')
$provenance = $null
if ($hasGit) {
    if ($RequireClean) {
        $status = Invoke-Checked 'git' @('-C', $project, 'status', '--porcelain')
        if ($status) { throw 'RequireClean: Git working tree has uncommitted changes.' }
    }
} else {
    foreach ($directory in @($project, (Split-Path -Parent $project))) {
        $manifestPath = Join-Path $directory 'release-manifest.json'
        if (Test-Path -LiteralPath $manifestPath -PathType Leaf) {
            $candidate = Get-Content -Raw -Encoding UTF8 -LiteralPath $manifestPath | ConvertFrom-Json
            if ($candidate.git_commit -match '\A(?:[0-9a-f]{40}|[0-9a-f]{64})\z' -and
                $candidate.git_ref -and $candidate.git_ref -ne 'unknown') {
                $provenance = $candidate
                break
            }
        }
    }
    if ($RequireClean -and ($null -eq $provenance -or $provenance.git_dirty -isnot [bool] -or $provenance.git_dirty)) {
        throw 'RequireClean: a release manifest with Git commit, ref and git_dirty=false is required.'
    }
}

# 在独立的公开源码树中安装前端依赖和运行 PyInstaller --onedir 打包。
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$scratch = Join-Path $tempRoot ('inkdraft-portable-' + [guid]::NewGuid().ToString('N'))
$sourceTree = Join-Path $scratch 'inkdraft-studio'
$dist = Join-Path $project 'dist'
$previousBytecode = $env:PYTHONDONTWRITEBYTECODE
New-Item -ItemType Directory -Path $scratch | Out-Null
Push-Location -LiteralPath $project
try {
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $exportArgs = @('-X', 'utf8', 'scripts/build_public_release.py', '--output', $sourceTree)
    if ($SkipFrontendBuild) { $exportArgs += '--require-frontend-dist' }
    Invoke-Checked $python $exportArgs
    if ($hasGit) {
        $provenance = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $scratch 'release-manifest.json') | ConvertFrom-Json
        if ($RequireClean -and ($provenance.git_commit -eq 'unknown' -or $provenance.git_ref -eq 'unknown' -or
            $provenance.git_dirty -isnot [bool] -or $provenance.git_dirty)) {
            throw 'RequireClean: failed to verify clean Git provenance during source export.'
        }
    }
    $gitCommit = 'unknown'
    $gitRef = 'unknown'
    $gitDirty = 'unknown'
    if ($null -ne $provenance) {
        $gitCommit = $provenance.git_commit
        $gitRef = $provenance.git_ref
        if ($provenance.git_dirty -is [bool]) { $gitDirty = $provenance.git_dirty.ToString().ToLowerInvariant() }
    }
    Set-Location -LiteralPath $sourceTree
    if (-not $SkipFrontendBuild) {
        Push-Location -LiteralPath 'studio_app/frontend'
        try {
            Invoke-Checked 'npm.cmd' @('ci')
            Invoke-Checked 'npm.cmd' @('run', 'build')
        } finally { Pop-Location }
    }
    Invoke-Checked $python @('-X', 'utf8', 'scripts/build_public_release.py', '--check-frontend-dist', 'studio_app/frontend/dist')
    Invoke-Checked $python @('-X', 'utf8', 'scripts/build_public_release.py', '--scan-only', 'studio_app/frontend/dist')
    Invoke-Checked $python @('-X', 'utf8', '-m', 'PyInstaller', '--noconfirm', '--clean',
        'studio_app/packaging/inkdraft_studio.spec')

    $bundle = Join-Path $sourceTree 'dist/InkDraftStudio'
    $bundleFonts = Join-Path $bundle 'fonts'
    New-Item -ItemType Directory -Path $bundleFonts -Force | Out-Null
    Copy-Item -LiteralPath 'fonts/README.md' -Destination $bundleFonts -Force
    Copy-Item -LiteralPath 'licenses/fonts/OFL.txt' -Destination (Join-Path $bundleFonts 'OFL.txt') -Force

    # Hash the same bytes that will be written into the bundle.
    $copyFonts = @'
import hashlib
import json
import sys
from pathlib import Path

from inkdraft_core.font_registry import OPEN_FONT_CATALOG

source, destination = map(Path, sys.argv[1:])
catalog = {row['filename']: row for row in OPEN_FONT_CATALOG if row['license'] == 'SIL OFL 1.1'}
bundled = []
skipped = []
if source.is_dir() and not (source.is_symlink() or source.is_junction()):
    for path in sorted(source.iterdir()):
        if path.suffix.lower() not in ('.ttf', '.otf', '.ttc', '.otc', '.woff', '.woff2', '.pfb', '.pfa'):
            continue
        row = catalog.get(path.name)
        if row is None or path.is_symlink() or not path.is_file() or path.stat().st_size != row['bytes']:
            skipped.append(path.name)
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != row['sha256']:
            skipped.append(path.name)
            continue
        (destination / row['filename']).write_bytes(data)
        bundled.append({key: row[key] for key in ('filename', 'family', 'sha256')})
print(json.dumps(dict(bundled=bundled, skipped=skipped), ensure_ascii=True))
'@
    $fontReport = Invoke-Checked $python @('-X', 'utf8', '-c', $copyFonts,
        (Join-Path $project 'fonts'), $bundleFonts) | ConvertFrom-Json
    foreach ($skipped in $fontReport.skipped) { Write-Warning "Skipped unverified font: $skipped" }
    $fontList = '本次构建未预装字体。'
    if ($fontReport.bundled.Count -gt 0) {
        $fontList = ($fontReport.bundled | ForEach-Object {
            '- ``{0}`` | {1} | ``{2}``' -f $_.filename, $_.family, $_.sha256
        }) -join "`n"
    }

    # 随绿色发布包根路径附齐 LICENSE（AGPL-3.0）、THIRD_PARTY_NOTICES.md、OFL.txt、start_studio.bat 与 SOURCE.md
    Copy-Item -LiteralPath 'LICENSE', 'THIRD_PARTY_NOTICES.md', 'studio_app/packaging/start_studio.bat' -Destination $bundle -Force
    Copy-Item -LiteralPath 'licenses/fonts/OFL.txt' -Destination (Join-Path $bundle 'OFL.txt') -Force

    $sourceMd = @"
# InkDraft Studio 对应源码与构建说明 (SOURCE)

本 Windows 便携分发版依据 **GNU Affero General Public License v3.0 (AGPL-3.0)** 分发，随附完整的运行许可与对应源码指引：

- **构建 Git Commit Hash**：``$gitCommit``
- **版本 / Tag 参考**：``$gitRef``
- **源码有未提交变更**：``$gitDirty``
- **构建时间 (UTC)**：``$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))``
- **许可协议**：项目自身源码与内置 PyMuPDF/MuPDF 遵循 AGPL-3.0（完整正文见本目录 ``LICENSE``）；随包字体遵循 SIL OFL 1.1（完整正文见 ``OFL.txt`` 与 ``fonts/OFL.txt``）；其余第三方依赖清单见 ``THIRD_PARTY_NOTICES.md`` 与 ``_internal/licenses/PYTHON_COMPONENTS.md``。

## 预装字体（文件名 / 字体族 / SHA-256）

$fontList

## 如何获取或打包对应完整源码 ZIP

1. 在源码仓库中检出对应提交：
   ``````powershell
   git checkout $gitCommit
   ``````
2. 使用仓内审计脚本生成可独立分发的对应完整源码目录与源码 ZIP：
   ``````powershell
   python -X utf8 scripts/build_public_release.py --output ./public_release/inkdraft-studio --require-frontend-dist --overwrite
   ``````
   生成的 ``inkdraft-studio.zip`` 与 ``release-manifest.json`` 即为该构建对应的完整源码归档。
"@
    [IO.File]::WriteAllText((Join-Path $bundle 'SOURCE.md'), $sourceMd, [Text.UTF8Encoding]::new($false))

    # 校验除 fonts/ 外的目录不夹带意外字体/模型/PDF 文件
    $blocked = @('.ttf','.otf','.woff','.woff2','.ttc','.otc','.pfb','.pfa','.npz','.pt','.pth','.ckpt','.onnx','.pdf')
    $unexpected = Get-ChildItem -LiteralPath $bundle -Recurse -File | Where-Object {
        $_.Extension.ToLowerInvariant() -in $blocked -and -not $_.FullName.StartsWith($bundleFonts, [StringComparison]::OrdinalIgnoreCase)
    }
    if ($unexpected) { throw ('Unexpected bundled resource: ' + $unexpected[0].FullName) }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zipName = 'InkDraftStudio-windows-x64.zip'
    $archive = Join-Path $scratch $zipName
    [IO.Compression.ZipFile]::CreateFromDirectory($bundle, $archive, 'Optimal', $true)
    [IO.Directory]::CreateDirectory($dist) | Out-Null
    $destZip = Join-Path $dist $zipName
    Copy-Item -LiteralPath $archive -Destination $destZip -Force
    $zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $destZip).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText(($destZip + '.sha256'), "$zipHash  $zipName`n", [Text.UTF8Encoding]::new($false))
    Write-Output "$destZip  SHA256=$zipHash"
} finally {
    Pop-Location
    $env:PYTHONDONTWRITEBYTECODE = $previousBytecode
    $resolved = (Resolve-Path -LiteralPath $scratch).Path
    if ([IO.Path]::GetDirectoryName($resolved) -eq $tempRoot.TrimEnd('\','/') -and
        [IO.Path]::GetFileName($resolved) -match '^inkdraft-portable-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
