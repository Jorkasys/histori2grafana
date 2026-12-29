<#
.SYNOPSIS
    Собирает комплект historian2grafana для компьютера без интернета.

.DESCRIPTION
    Запускается на компьютере С интернетом. Скачивает Python (переносной, без
    установки), библиотеки приложения, PostgreSQL и Grafana для Windows и
    складывает всё вместе с приложением в одну папку и архив:

        dist\historian2grafana-offline.zip

    Архив переносится на компьютер без интернета, распаковывается, и там
    приложение запускается файлом start.bat. Docker не нужен.

    С ключом -Update собирает только обновление: файлы приложения без Python,
    PostgreSQL и Grafana (меньше мегабайта, интернет не нужен):

        dist\historian2grafana-update-<версия>.zip

    Его содержимое копируется поверх уже работающего комплекта; данные в папке
    data и настройки в .env остаются.

    С ключом -GrafanaOnly собирает архив для замены runtime\grafana
    в существующем комплекте:

        dist\historian2grafana-grafana-<версия Grafana>.zip

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File offline\build-offline.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File offline\build-offline.ps1 -Update
#>
param(
    [string]$PythonVersion = '3.13.16',
    [string]$PostgresVersion = '16.15-1',
    [string]$GrafanaVersion = '12.4.15',
    [string]$OutDir = '',
    [switch]$Update,
    [switch]$GrafanaOnly
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # иначе Invoke-WebRequest качает в разы медленнее
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
Add-Type -AssemblyName System.IO.Compression.FileSystem

$Project = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) { $OutDir = Join-Path $Project 'dist' }
$Cache = Join-Path $OutDir 'downloads'
$Bundle = Join-Path $OutDir 'historian2grafana-offline'
$Zip = "$Bundle.zip"
$Unpack = Join-Path $OutDir 'unpack'

function Step([string]$Text) {
    Write-Host ''
    Write-Host "== $Text" -ForegroundColor Cyan
}

function Fetch([string]$Url, [string]$Name) {
    $file = Join-Path $Cache $Name
    if (Test-Path $file) {
        Write-Host "   уже скачан: $Name"
        return $file
    }
    Write-Host "   скачиваю $Url"
    $part = "$file.part"
    try {
        Invoke-WebRequest -Uri $Url -OutFile $part -UseBasicParsing
    } catch {
        throw "не удалось скачать $Url : $($_.Exception.Message)"
    }
    Move-Item $part $file
    return $file
}

function Exists([string]$Path) {
    # Только что удалённая папка несколько секунд «удаляется», и Test-Path
    # отвечает «Access denied». Считаем, что она ещё есть
    try { return (Test-Path $Path) } catch { return $true }
}

function Wipe([string]$Path) {
    if (-not (Exists $Path)) { return }
    $buildRoot = (Resolve-Path -LiteralPath $OutDir).ProviderPath.TrimEnd('\')
    $target = (Resolve-Path -LiteralPath $Path).ProviderPath
    if (-not $target.StartsWith($buildRoot + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Папка находится за пределами каталога сборки: $target"
    }
    $directory = Get-Item -LiteralPath $target -Force
    while ($null -ne $directory) {
        if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Каталог сборки содержит ссылку в пути: $($directory.FullName)"
        }
        $directory = $directory.Parent
    }
    Remove-Item -LiteralPath $target -Recurse -Force
}

function Unzip([string]$Archive, [string]$Destination) {
    Wipe $Destination
    [IO.Compression.ZipFile]::ExtractToDirectory($Archive, $Destination)
}

function UnzipPostgres([string]$Archive, [string]$Destination) {
    # Из архива EDB берём только сервер (bin, lib, share) и лицензии:
    # pgAdmin, StackBuilder, документация и символы не нужны
    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName.Replace('\', '/')
            if ($name.EndsWith('/')) { continue }
            if ($name -notmatch '^pgsql/((bin|lib|share)/.+|[^/]+\.txt)$') { continue }
            $target = Join-Path $Destination $name.Substring(6).Replace('/', '\')
            $dir = Split-Path $target
            if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $target, $true)
        }
    } finally {
        $zip.Dispose()
    }
}

function Run([string]$Exe, [string[]]$Arguments) {
    # Предупреждения программ в stderr не повод останавливать сборку, смотрим код выхода
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $Exe @Arguments
    $code = $LASTEXITCODE
    $ErrorActionPreference = $saved
    if ($code -ne 0) { throw "команда завершилась с ошибкой ($code): $Exe $($Arguments -join ' ')" }
}

function InstallGrafana([string]$Target, [string]$ExtractDir) {
    Step "Grafana $GrafanaVersion"
    if ($GrafanaVersion -eq '12.4.15') {
        $name = 'grafana_12.4.15_42834062533_windows_amd64.tar.gz'
        $archive = Fetch "https://dl.grafana.com/grafana/release/12.4.15/$name" $name
        $sha256 = '99458ac135c7971d80039c9aa4975abeefc9c65718039174e95e5f28cd1ff58a'
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha256) {
            throw "Контрольная сумма Grafana не совпала. Замените $archive архивом от Grafana Labs."
        }
        New-Item -ItemType Directory -Path $ExtractDir | Out-Null
        # Метки времени из эпохи Unix не представимы в DOS-полях ZIP.
        Run 'tar.exe' @('-xmzf', $archive, '-C', $ExtractDir)
    } else {
        $name = "grafana-$GrafanaVersion.windows-amd64.zip"
        $archive = Fetch "https://dl.grafana.com/oss/release/$name" $name
        [IO.Compression.ZipFile]::ExtractToDirectory($archive, $ExtractDir)
    }
    $top = @(Get-ChildItem -LiteralPath $ExtractDir -Directory | Where-Object {
        Test-Path -LiteralPath (Join-Path $_.FullName 'bin\grafana.exe')
    })
    if ($top.Count -ne 1) { throw "Не найдена папка с Grafana в $archive" }
    Move-Item -LiteralPath $top[0].FullName -Destination $Target
}

function CopyApp([string]$Target) {
    # Файлы приложения одинаковые в полном комплекте и в обновлении
    foreach ($dir in 'app', 'web', 'grafana', 'docker') {
        if ($dir -eq 'web') {
            # Только файлы интерфейса. Локальные иллюстрации и вложения остаются на ПК.
            New-Item -ItemType Directory -Force "$Target\web\help" | Out-Null
            Copy-Item "$Project\web\*.js", "$Project\web\*.css", "$Project\web\index.html", "$Project\web\favicon.svg" "$Target\web"
            Copy-Item "$Project\web\js", "$Project\web\vendor" "$Target\web" -Recurse
            Copy-Item "$Project\web\help\scripts.html", "$Project\web\help\guide.css" "$Target\web\help"
        } else {
            Copy-Item "$Project\$dir" "$Target\$dir" -Recurse
        }
        Get-ChildItem "$Target\$dir" -Directory -Recurse -Filter '__pycache__' |
            ForEach-Object { Wipe $_.FullName }
    }
    Copy-Item "$Project\offline\launcher.py", "$Project\offline\maintenance.py" $Target
    Copy-Item "$Project\offline\*.bat" $Target
    Copy-Item "$Project\README.md", "$Project\CHANGES.md", "$Project\LICENSE" $Target
    Copy-Item "$Project\.env.example" "$Target\.env.example"
    New-Item -ItemType Directory -Force "$Target\docs" | Out-Null
    New-Item -ItemType Directory -Force "$Target\docs\img" | Out-Null
    Copy-Item "$Project\docs\img\overview.png" "$Target\docs\img\overview.png"
    foreach ($name in 'ROADMAP.md', 'OFFLINE.md', 'SCRIPTS.md', 'TIMESCALEDB.md', 'INSTALL.md', 'SHIFTS.md', 'CALCULATIONS.md', 'BALANCES.md', 'DASHBOARDS.md', 'EVENTS.md', 'INTERFACE.md', 'DIAGRAMS.md', 'ASSET_LINKS.md', 'ACCESS.md') {
        Copy-Item "$Project\docs\$name" "$Target\docs\$name"
    }
}

if ($Update -and $GrafanaOnly) { throw 'Укажите только -Update или -GrafanaOnly.' }

if ($GrafanaOnly) {
    New-Item -ItemType Directory -Force $Cache | Out-Null
    $outRoot = (Resolve-Path -LiteralPath $OutDir).Path
    $stage = Join-Path $outRoot ('grafana-build-' + [guid]::NewGuid().ToString('N'))
    $payload = Join-Path $stage 'payload'
    $runtime = Join-Path $payload 'runtime'
    $output = Join-Path $outRoot "historian2grafana-grafana-$GrafanaVersion.zip"
    New-Item -ItemType Directory -Path $runtime -Force | Out-Null
    try {
        InstallGrafana (Join-Path $runtime 'grafana') (Join-Path $stage 'unpack')
        $packed = Join-Path $stage 'grafana.zip'
        [IO.Compression.ZipFile]::CreateFromDirectory($payload, $packed,
            [IO.Compression.CompressionLevel]::Optimal, $false)
        Move-Item -LiteralPath $packed -Destination $output -Force
        Write-Host "Готово: $output" -ForegroundColor Green
    } finally {
        $resolvedStage = (Resolve-Path -LiteralPath $stage).Path
        if ((Split-Path -Parent $resolvedStage) -eq $outRoot -and
            (Split-Path -Leaf $resolvedStage) -match '^grafana-build-[a-f0-9]{32}$') {
            Remove-Item -LiteralPath $resolvedStage -Recurse -Force
        }
    }
    return
}

if ($Update) {
    $version = [regex]::Match((Get-Content "$Project\app\__init__.py" -Raw -Encoding UTF8),
                              '__version__ = "([^"]+)"').Groups[1].Value
    $UpdateRoot = Join-Path $OutDir "historian2grafana-update-$version"
    $UpdateZip = "$UpdateRoot.zip"
    Step "Обновление ${version}: только файлы приложения"
    Wipe $UpdateRoot
    # Внутри папка с тем же именем, что у комплекта, чтобы распакованное легло поверх
    New-Item -ItemType Directory -Force "$UpdateRoot\historian2grafana-offline" | Out-Null
    CopyApp "$UpdateRoot\historian2grafana-offline"
    # Шаги установки кладём в корень архива рядом с папкой. Для Блокнота: UTF-8 с BOM, CRLF
    $howto = (Get-Content "$Project\offline\update-howto.txt" -Raw -Encoding UTF8).Replace('{version}', $version)
    [IO.File]::WriteAllText("$UpdateRoot\Как обновить.txt", ($howto -replace "`r?`n", "`r`n"),
                            (New-Object Text.UTF8Encoding $true))
    if (Test-Path $UpdateZip) { Remove-Item $UpdateZip -Force }
    [IO.Compression.ZipFile]::CreateFromDirectory($UpdateRoot, $UpdateZip,
        [IO.Compression.CompressionLevel]::Optimal, $false)
    Wipe $UpdateRoot
    $sha256 = (Get-FileHash -LiteralPath $UpdateZip -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText("$UpdateZip.sha256", "$sha256  $(Split-Path -Leaf $UpdateZip)`n",
                            [Text.Encoding]::ASCII)
    $size = [math]::Round((Get-Item $UpdateZip).Length / 1KB)
    Write-Host ''
    Write-Host "Готово: $UpdateZip ($size КБ)" -ForegroundColor Green
    Write-Host 'Как поставить, написано в «Как обновить.txt» в архиве и в README.md, раздел «Обновление комплекта»'
    return
}

New-Item -ItemType Directory -Force $Cache | Out-Null
Wipe $Bundle
Wipe $Unpack
New-Item -ItemType Directory -Force "$Bundle\runtime" | Out-Null

# --------------------------------------------------------------- Python
Step "Python $PythonVersion (переносной, без установки)"
$pyZip = Fetch "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" `
               "python-$PythonVersion-embed-amd64.zip"
$PyDir = "$Bundle\runtime\python"
Unzip $pyZip $PyDir
# Переносной Python по умолчанию не видит библиотеки и папку приложения:
# разрешаем Lib\site-packages и корень комплекта (..\..)
$pth = Get-ChildItem $PyDir -Filter 'python*._pth' | Select-Object -First 1
$stdlib = (Get-Content $pth.FullName | Where-Object { $_ -match '\.zip$' }) -join "`r`n"
Set-Content $pth.FullName -Encoding ASCII -Value "$stdlib`r`n.`r`nLib\site-packages`r`n..\..`r`nimport site"

Step 'Библиотеки приложения'
$getPip = Fetch 'https://bootstrap.pypa.io/get-pip.py' 'get-pip.py'
$python = "$PyDir\python.exe"
Run $python @($getPip, '--no-warn-script-location', '--disable-pip-version-check', '--quiet')
Run $python @('-m', 'pip', 'install', '--no-warn-script-location', '--disable-pip-version-check',
              '--quiet', '--no-cache-dir', '-r', "$Project\requirements.txt")
# Без интернета pip на целевом компьютере не пригодится
Run $python @('-m', 'pip', 'uninstall', '--yes', '--quiet', 'pip')

# ----------------------------------------------------------- PostgreSQL
Step "PostgreSQL $PostgresVersion"
$pgZip = Fetch "https://get.enterprisedb.com/postgresql/postgresql-$PostgresVersion-windows-x64-binaries.zip" `
               "postgresql-$PostgresVersion-windows-x64-binaries.zip"
UnzipPostgres $pgZip "$Bundle\runtime\pgsql"
if (-not (Test-Path "$Bundle\runtime\pgsql\bin\pg_ctl.exe")) {
    throw 'в архиве PostgreSQL не найден bin\pg_ctl.exe'
}
# PostgreSQL нужна библиотека Visual C++. На чистой Windows её может не быть,
# кладём рядом (так Microsoft разрешает распространять эти файлы)
foreach ($dll in 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll') {
    $source = "$env:WINDIR\System32\$dll"
    if (Test-Path $source) {
        Copy-Item $source "$Bundle\runtime\pgsql\bin\$dll" -Force
    } else {
        Write-Warning "$dll не найден на этом компьютере — на целевом нужен Visual C++ Redistributable"
    }
}

# --------------------------------------------------------------- Grafana
InstallGrafana "$Bundle\runtime\grafana" $Unpack
Wipe $Unpack
# Документация, storybook и карты исходников для работы не нужны
foreach ($extra in 'docs', 'storybook', 'npm-artifacts', 'packaging', 'public\test') {
    Wipe "$Bundle\runtime\grafana\$extra"
}
Get-ChildItem "$Bundle\runtime\grafana\public" -Recurse -File -Filter '*.map' | Remove-Item -Force

# ------------------------------------------------------------ приложение
Step 'Приложение'
CopyApp $Bundle

Step 'Проверка: библиотеки импортируются'
Push-Location $Bundle
try {
    # Без кавычек внутри: Windows PowerShell 5.1 теряет их при передаче программе
    Run $python @('-c', 'import app.main, asyncpg, pyodbc, pymssql, uvicorn')
    Write-Host '   ok'
} finally {
    Pop-Location
}

# ----------------------------------------------------------------- архив
Step 'Архив'
if (Test-Path $Zip) { Remove-Item $Zip -Force }
[IO.Compression.ZipFile]::CreateFromDirectory($Bundle, $Zip,
    [IO.Compression.CompressionLevel]::Optimal, $true)
$size = [math]::Round((Get-Item $Zip).Length / 1MB)
Write-Host ''
Write-Host "Готово: $Zip ($size МБ)" -ForegroundColor Green
Write-Host 'Перенесите архив на компьютер без интернета, распакуйте в корень любого диска (C:\, D:\ ...)'
Write-Host 'и запустите start.bat из получившейся папки historian2grafana-offline'
