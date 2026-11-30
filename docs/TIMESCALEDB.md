# TimescaleDB в Windows-комплекте historian2grafana

## Что устанавливать и куда

Установите **TimescaleDB Community для PostgreSQL 16 x64** в PostgreSQL, который запускает сам комплект. В проверенной сборке версия PostgreSQL — **16.15**. Перед установкой проверьте фактическую версию на целевом ПК и совместимость именно вашего выпуска TimescaleDB с этой версией. Community включает сжатие истории. AVEVA и FactoryTalk продолжат отдавать данные приложению через свои драйверы. TimescaleDB меняет локальное хранение скопированных значений. [Выпуски TimescaleDB](https://github.com/timescale/timescaledb/releases) · [Сравнение редакций](https://www.tigerdata.com/docs/get-started/choose-your-path/timescaledb-editions)

| Что | Где в Windows-комплекте |
| --- | --- |
| Исполняемые файлы PostgreSQL | `runtime\pgsql\bin` |
| Данные PostgreSQL и его конфигурация | `data\postgres` |
| Журнал PostgreSQL | `data\postgres.log` |
| Настройки портов и паролей | `.env` рядом со `start.bat` |
| База и основной пользователь | `historian` и `historian` |
| Адрес и порт PostgreSQL по умолчанию | `127.0.0.1:55432` |
| История измерений | `public.tag_value`, время `ts`, идентификатор `tag_id` |

При запуске приложение ищет установленное расширение, регистрирует его в базе `historian` и преобразует `tag_value` в гипертаблицу. Затем оно настраивает однодневные чанки и сжатие чанков старше семи дней с группировкой по `tag_id` и сортировкой по `ts DESC`. Сжатие работает в фоне, поэтому объём на диске после запуска уменьшается постепенно. Преобразование существующей таблицы блокирует её и может потребовать заметного дополнительного места для данных, индексов и WAL. Первую установку проведите на копии. [Установка на Windows](https://www.tigerdata.com/docs/get-started/choose-your-path/install-timescaledb) · [Преобразование существующей таблицы](https://www.tigerdata.com/docs/reference/timescaledb/hypertables/create_hypertable)

## 1. Проверка рабочей базы и создание дампа

Откройте PowerShell под учётной записью, которой обычно запускаете комплект. Замените три пути своими. `$kit` — папка со `start.bat` и `runtime`, `$trial` — новая соседняя папка для репетиции, `$backup` — отдельная папка для резервных копий. Если рабочий `DB_PORT` отличается от стандартного, подставьте его в `$prodPort`. Оставляйте окно PowerShell открытым между шагами, чтобы переменные сохранились.

```powershell
$kit = 'D:\Historian\historian2grafana-offline'
$trial = 'D:\Historian\historian2grafana-timescale-test'
$backup = 'E:\Historian-backup\before-timescale'
$prodPort = 55432
$trialPort = 55433
$prodBin = Join-Path $kit 'runtime\pgsql\bin'
$trialBin = Join-Path $trial 'runtime\pgsql\bin'
$trialData = Join-Path $trial 'data\postgres'
$trialLog = Join-Path $trial 'data\postgres.log'
$dump = Join-Path $backup ('historian-' + (Get-Date -Format yyyyMMdd-HHmmss) + '.dump')
$prodConn = @('-h', '127.0.0.1', '-p', "$prodPort", '-U', 'historian')
$trialConn = @('-h', '127.0.0.1', '-p', "$trialPort", '-U', 'historian')

& (Join-Path $prodBin 'pg_config.exe') --version
Get-Content -LiteralPath (Join-Path $kit 'data\postgres\PG_VERSION')
& (Join-Path $prodBin 'psql.exe') @prodConn -X -v ON_ERROR_STOP=1 -d historian
```

Введите пароль `DB_PASSWORD` из рабочей `.env` по запросу. В `psql` проверьте, к какому экземпляру подключились:

```sql
SELECT version(), current_database(), current_user, inet_server_port();
SHOW config_file;
SHOW data_directory;
SHOW shared_preload_libraries;
SELECT pg_encoding_to_char(encoding) AS encoding, datcollate, datctype
FROM pg_database WHERE datname = current_database();
SELECT extname, extversion FROM pg_extension WHERE extname = 'timescaledb';
SELECT pg_size_pretty(pg_database_size(current_database())) AS database_size,
       pg_size_pretty(pg_total_relation_size('public.tag_value')) AS history_size;
\q
```

Этот сценарий начинается с обычного PostgreSQL. Если запрос к `pg_extension` уже показал TimescaleDB, сначала выясните состояние гипертаблицы и используйте порядок восстановления из раздела 6. Дамп содержит историю, скрипты и настройки подключения к Historian. Храните его и `.env` в папке с ограниченным доступом.

```powershell
New-Item -ItemType Directory -Force -Path $backup | Out-Null
& (Join-Path $prodBin 'pg_dump.exe') @prodConn -d historian -Fc -f $dump
if ($LASTEXITCODE -ne 0) { throw 'pg_dump завершился с ошибкой.' }
& (Join-Path $prodBin 'pg_restore.exe') --list $dump
if ($LASTEXITCODE -ne 0) { throw 'Архив не читается.' }
```

`pg_dump` делает согласованный снимок работающей базы. `--list` проверяет чтение оглавления. Полную проверку выполнит восстановление в следующем разделе. Оставьте на дисках место для дампа, восстановленной базы и WAL сверх размера существующего кластера. Замерьте реальный расход в репетиции. [Документация pg_dump](https://www.postgresql.org/docs/16/app-pgdump.html)

## 2. Восстановление на изолированной копии

1. Проверьте, что `$trial` — новая папка вне `$kit`, а порты `18000`, `13000` и `55433` свободны. Копия приложения слушает сеть, поэтому проводите репетицию на изолированной машине или ограничьте доступ к этим портам правилами Windows. Для копии используйте обычную учётную запись запуска. На этом этапе поднимайте только PostgreSQL.
2. Скопируйте комплект и отредактируйте `.env` **в копии**. Установите `APP_PORT=18000`, `GRAFANA_PORT=13000`, `DB_PORT=55433`. Оставьте `GRAFANA_URL` пустым, чтобы локальные ссылки открывали тестовую Grafana. Задайте тестовый `DB_PASSWORD`, который введёте при `initdb` и последующих подключениях, и отдельные тестовые пароли Grafana.

```powershell
$kitPath = [IO.Path]::GetFullPath($kit).TrimEnd('\') + '\'
$trialPath = [IO.Path]::GetFullPath($trial).TrimEnd('\') + '\'
if ((Test-Path -LiteralPath $trial) -or $trialPath.StartsWith($kitPath, 'OrdinalIgnoreCase')) {
    throw 'Для репетиции нужна новая папка вне рабочего комплекта.'
}
robocopy $kit $trial /E /XJ /XD (Join-Path $kit 'data')
if ($LASTEXITCODE -ge 8) { throw 'Не удалось скопировать комплект.' }
Get-NetTCPConnection -State Listen -LocalPort 18000,13000,$trialPort -ErrorAction SilentlyContinue
notepad (Join-Path $trial '.env')
```

Если проверка портов вернула строки, выберите другие порты и используйте их в `.env` и последующих командах. После изменения `$trialPort` заново задайте `$trialConn`. Команды инициализации ниже соответствуют штатному UTF-8 кластеру комплекта. Если рабочий кластер был создан отдельно с другими параметрами локали, воспроизведите их при инициализации тестовой базы.

```powershell
New-Item -ItemType Directory -Force -Path (Join-Path $trial 'data') | Out-Null
& (Join-Path $trialBin 'initdb.exe') -D $trialData -U historian -E UTF8 --no-locale -A scram-sha-256 -W
if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать тестовый кластер.' }
Add-Content -LiteralPath (Join-Path $trialData 'postgresql.conf') -Value "listen_addresses = '127.0.0.1'" -Encoding ascii
& (Join-Path $trialBin 'pg_ctl.exe') -D $trialData -l $trialLog -o "-p $trialPort" -w start
if ($LASTEXITCODE -ne 0) { throw 'Тестовый PostgreSQL не запустился.' }
& (Join-Path $trialBin 'createdb.exe') @trialConn --maintenance-db=postgres historian
if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать тестовую базу.' }
& (Join-Path $trialBin 'pg_restore.exe') @trialConn -d historian --exit-on-error --no-owner --no-acl $dump
if ($LASTEXITCODE -ne 0) { throw 'Восстановление не завершилось. Используйте новую тестовую базу.' }
& (Join-Path $trialBin 'psql.exe') @trialConn -X -v ON_ERROR_STOP=1 -d historian
```

`--no-owner --no-acl` подходит для репетиции штатной базы, где `historian` владеет объектами и приложение само создаёт роль `grafana_reader` с нужными правами. Если у рабочей базы есть дополнительные роли или выданные вручную права, сохраните их отдельно для восстановления. [Документация pg_restore](https://www.postgresql.org/docs/16/app-pgrestore.html)

В `psql` сначала проверьте, что сервер показывает порт копии и каталог `$trialData`. Затем **только в этой копии** отключите сохранённые задания обоих Historian до первого запуска приложения:

```sql
SELECT current_database(), inet_server_port(), current_setting('data_directory');

UPDATE public.app_setting
SET value = jsonb_set(value, '{enabled}', 'false'::jsonb)
WHERE key = 'historian' OR key LIKE 'historian:%';

SELECT key, value->>'enabled' AS enabled
FROM public.app_setting
WHERE key = 'historian' OR key LIKE 'historian:%'
ORDER BY key;
```

Сохраните результаты проверок ниже до преобразования. Повторите их на той же копии после миграции и после сжатия. Сравнение на копии с остановленным опросом даёт одинаковую исходную выборку. Полный подсчёт истории на большой базе сам может занять время.

```sql
SET TIME ZONE 'UTC';

SELECT count(*) AS rows, min(ts) AS first_time, max(ts) AS last_time
FROM public.tag_value;

SELECT t.source_id, count(*) AS tags, sum(s.row_count) AS recorded_rows,
       min(s.synced_until) AS oldest_watermark, max(s.synced_until) AS newest_watermark
FROM public.tag AS t
LEFT JOIN public.tag_sync AS s USING (tag_id)
GROUP BY t.source_id ORDER BY t.source_id;

SELECT source_id, tag_id, name
FROM public.tag
WHERE name IN (SELECT name FROM public.tag GROUP BY name HAVING count(DISTINCT source_id) > 1)
ORDER BY name, source_id LIMIT 20;

-- Замените 101 и 202 реальными tag_id из двух источников.
SELECT t.source_id, t.tag_id, t.name, v.ts, v.value, v.value_text, v.quality
FROM public.tag AS t
CROSS JOIN LATERAL (
    SELECT ts, value, value_text, quality
    FROM public.tag_value
    WHERE tag_id = t.tag_id
    ORDER BY ts DESC, value, value_text, quality LIMIT 10
) AS v
WHERE t.tag_id IN (101, 202)
ORDER BY t.source_id, t.tag_id, v.ts DESC, v.value, v.value_text, v.quality;

SELECT script_id, name FROM public.script ORDER BY script_id;
\q
```

## 3. Установка расширения в копию и преобразование истории

Остановите тестовый PostgreSQL. Узнайте пути, куда должен установить файлы ваш пакет:

```powershell
& (Join-Path $trialBin 'pg_ctl.exe') -D $trialData -m fast -w stop
if ($LASTEXITCODE -ne 0) { throw 'Сначала остановите тестовый PostgreSQL.' }
$trialPgConfig = Join-Path $trialBin 'pg_config.exe'
& $trialPgConfig --version
$libDir = & $trialPgConfig --pkglibdir
$shareDir = & $trialPgConfig --sharedir
$libDir
$shareDir
```

Для официального ZIP-пакета, содержащего `setup.exe`, откройте отдельное окно PowerShell с правами администратора. Укажите полный путь к `runtime\pgsql\bin` **копии** и папку распакованного установщика. `PATH` здесь меняется только для этого процесса PowerShell и его дочерних процессов. Во время установки проверьте путь `pg_config`, который выводит установщик. Пропустите автоматическую настройку `timescaledb-tune`, чтобы установить preload в нужном `postgresql.conf` вручную. Если установщик предлагает другую папку PostgreSQL или требует зарегистрированную службу, прервите установку и рассмотрите варианты из раздела 8.

```powershell
$targetBin = 'D:\Historian\historian2grafana-timescale-test\runtime\pgsql\bin'
$setupDir = 'D:\Installers\timescaledb'
$oldPath = $env:Path
try {
    $env:Path = "$targetBin;$oldPath"
    $resolvedPgConfig = (Get-Command pg_config.exe -CommandType Application | Select-Object -First 1).Source
    if ($resolvedPgConfig -ne (Join-Path $targetBin 'pg_config.exe')) { throw 'Выбран другой PostgreSQL.' }
    Push-Location -LiteralPath $setupDir
    try { .\setup.exe } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw 'Установщик завершился с ошибкой.' }
} finally {
    $env:Path = $oldPath
}
```

Официальные Windows-пакеты требуют подходящих OpenSSL и Visual C++ Redistributable. Сверьте требования своего выпуска. Если PostgreSQL говорит, что модуль отсутствует, хотя DLL на месте, проверьте зависимости DLL и разрядность. [Требования TimescaleDB](https://www.tigerdata.com/docs/get-started/choose-your-path/install-timescaledb) · [Microsoft Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist/)

Вернитесь в обычное окно PowerShell и проверьте файлы в каталогах `pg_config`:

```powershell
Get-ChildItem -LiteralPath $libDir -Filter 'timescaledb*.dll' -Name
$extDir = Join-Path $shareDir 'extension'
Get-Item -LiteralPath (Join-Path $extDir 'timescaledb.control')
Get-ChildItem -LiteralPath $extDir -Filter 'timescaledb--*.sql' -Name | Select-Object -First 5
notepad (Join-Path $trialData 'postgresql.conf')
```

В `postgresql.conf` задайте `shared_preload_libraries = 'timescaledb'`. Если параметр уже содержит другие библиотеки, добавьте `timescaledb` к списку, например `shared_preload_libraries = 'timescaledb,pg_stat_statements'`. Если после запуска значение отличается, проверьте `postgresql.auto.conf` и включаемые файлы. Изменение требует перезапуска PostgreSQL. [Установка и зависимости Windows](https://www.tigerdata.com/docs/get-started/choose-your-path/install-timescaledb)

```powershell
& (Join-Path $trialBin 'pg_ctl.exe') -D $trialData -l $trialLog -o "-p $trialPort" -w start
if ($LASTEXITCODE -ne 0) {
    Get-Content -LiteralPath $trialLog -Tail 30
    throw 'Проверьте журнал PostgreSQL.'
}
& (Join-Path $trialBin 'psql.exe') @trialConn -X -v ON_ERROR_STOP=1 -d historian
```

Зарегистрируйте расширение и выполните преобразование с включённым замером времени. Во втором окне PowerShell записывайте свободное место на разделе копии через `Get-PSDrive -Name D | Select-Object Name, Free`, подставив букву своего диска. Запишите минимальное свободное место за перенос и итоговый размер. Команда преобразования использует параметры текущей версии приложения:

```sql
SHOW config_file;
SHOW data_directory;
SHOW shared_preload_libraries;
SELECT name, default_version FROM pg_available_extensions WHERE name = 'timescaledb';
CREATE EXTENSION IF NOT EXISTS timescaledb;
SELECT extversion FROM pg_extension WHERE extname = 'timescaledb';

\timing on
SELECT create_hypertable('public.tag_value', 'ts',
    chunk_time_interval => INTERVAL '1 day', migrate_data => TRUE, if_not_exists => TRUE);

SELECT hypertable_schema, hypertable_name, num_chunks, compression_enabled
FROM timescaledb_information.hypertables
WHERE hypertable_schema = 'public' AND hypertable_name = 'tag_value';
```

Если пакет несовместим с вызовами `create_hypertable` или `add_compression_policy` из текущей версии проекта, подберите совместимый выпуск и повторите репетицию. Новый API `add_columnstore_policy` можно рассмотреть при отдельном обновлении кода и проверке переключения существующей политики. [API columnstore](https://www.tigerdata.com/docs/reference/timescaledb/hypercore/add_columnstore_policy)

После сверки SQL выйдите через `\q`, запустите `start.bat` из `$trial` под обычной учётной записью и проверьте приложение на `http://localhost:18000`. Приложение увидит существующую гипертаблицу и настроит политику сжатия и доступ `grafana_reader`. Проверьте журнал запуска и задачи из раздела 5. В Grafana на `http://localhost:13000` импортируйте JSON нужного дашборда или создайте его из приложения. Для одного и того же фиксированного периода сравните с рабочей системой график накопленного перевеса, числовую панель и число взвешиваний. Подробный пример скрипта есть в [инструкции по скриптам](SCRIPTS.md).

## 4. Переход на рабочем ПК и откат

Оцените окно обслуживания по времени создания финальной резервной копии, преобразования и проверки. Сделайте переход после удачной репетиции с теми же версиями PostgreSQL и TimescaleDB и достаточным свободным местом.

1. Закройте окно приложения со `start.bat` и запустите `stop.bat` из **рабочего** комплекта. Проверьте `pg_ctl status` для рабочего `data\postgres` и завершение Grafana. Скопируйте остановленный комплект целиком в новую резервную папку, включая `runtime\pgsql`, `data` и `.env`. В `data` также хранятся база Grafana и дашборды приложения. Для локального переноса с резервной копией на другой диск подойдёт `robocopy` с `/E /XJ` и проверкой кода возврата `0–7`. Если в кластере есть внешние табличные пространства, потребуется отдельно сохранить и проверить их содержимое.
2. Установите точно тот же пакет в **рабочий** `runtime\pgsql`, выставив его `pg_config` и проверив DLL и SQL-файлы. Настройте preload в рабочем `postgresql.conf`. Запустите только рабочий PostgreSQL через `pg_ctl`, подставив рабочие пути и порт в команды раздела 3. Выполните `CREATE EXTENSION` и преобразование вручную, пока приложение остановлено. Так опрос Historian и запросы Grafana начнутся после миграции.
3. Проверьте объём, границы архива, источники и скрипты до возобновления опроса. Запустите рабочий `start.bat`. Убедитесь, что оба источника продолжают копирование от своих отметок `synced_until`, новые записи видны в графиках и нет ошибок сжатия или прав доступа. После догрузки измерьте задержку обоих источников во время обычной работы и фонового сжатия.
4. Для отката остановите приложение, Grafana и PostgreSQL. Переименуйте папку после миграции и верните резервную копию целого комплекта на её прежний путь. Запустите её обычным способом. Снимок вернёт состояние на момент остановки, а опрос догрузит значения, которые ещё доступны в обоих Historian. Перед откатом отдельно сохраните изменённые после перехода настройки, скрипты и дашборды, если они понадобятся.

Если окно получается слишком длинным, рассмотрите подготовку новой гипертаблицы и пакетный перенос по времени с коротким финальным переключением. `write_window` в приложении удаляет и заново вставляет значения при повторном чтении окна. Поэтому схема синхронизации, которая подхватывает только новые вставки, потеряет исправления или создаст дубликаты. Такой переход требует учёта удалений, сверки интервалов и сохранения связей с представлением `tag_latest`, тегами и правами Grafana. [Пакетная миграция](https://www.tigerdata.com/docs/learn/tutorials/migrate-a-table-to-a-hypertable)

## 5. Сжатие и контроль производительности

### Объём и фоновые задачи

До перехода записывайте `pg_total_relation_size('public.tag_value')`. Для гипертаблицы используйте `hypertable_detailed_size`, учитывающую чанки:

```sql
SELECT pg_size_pretty(table_bytes) AS tables,
       pg_size_pretty(index_bytes) AS indexes,
       pg_size_pretty(toast_bytes) AS toast,
       pg_size_pretty(total_bytes) AS total
FROM hypertable_detailed_size('public.tag_value');

SELECT count(*) AS chunks, count(*) FILTER (WHERE is_compressed) AS compressed
FROM timescaledb_information.chunks
WHERE hypertable_schema = 'public' AND hypertable_name = 'tag_value';

SELECT j.job_id, j.proc_name, j.scheduled, j.config,
       s.last_run_status, s.last_successful_finish, s.total_failures, j.next_start
FROM timescaledb_information.jobs AS j
LEFT JOIN timescaledb_information.job_stats AS s USING (job_id)
WHERE j.hypertable_schema = 'public' AND j.hypertable_name = 'tag_value'
ORDER BY j.job_id;
```

Для оценки на копии можно выбрать один старый несжатый чанк, завершившийся более семи дней назад. Подставьте имя из результата в команду ниже. `compress_chunk` относится к тому же семейству API, что и политика сжатия приложения. Замерьте размер и повторите SQL-проверки из раздела 2.

```sql
SELECT format('%I.%I', chunk_schema, chunk_name) AS old_chunk
FROM timescaledb_information.chunks
WHERE hypertable_schema = 'public' AND hypertable_name = 'tag_value'
  AND NOT is_compressed AND range_end < now() - INTERVAL '7 days'
ORDER BY range_end LIMIT 1;

-- Пример. Подставьте конкретное имя, полученное предыдущим запросом.
-- SELECT compress_chunk('_timescaledb_internal._hyper_1_10_chunk'::regclass);
```

Результат по одному чанку зависит от числа записей на тег, качества и повторяемости значений. Для оценки экономии по всему архиву сравнивайте одинаковый набор данных после обработки фоновых задач. Свободное место на разделе проверяйте отдельно, поскольку WAL, дампы и Grafana тоже занимают место. [Размер гипертаблицы](https://www.tigerdata.com/docs/reference/timescaledb/hypertables) · [Статистика задач](https://www.tigerdata.com/docs/reference/timescaledb/informational-views/job_stats)

### Интервалы, задержка и длительные выборки

- Начните с **одного дня на чанк и семи дней до сжатия**. По `chunks_detailed_size('public.tag_value')` оцените размер индексов активно пополняемых чанков. Рекомендация TimescaleDB — ориентир порядка четверти оперативной памяти под эти индексы. На общем ПК оставьте память и для Grafana, и для приложения. Меняйте интервал через `set_chunk_time_interval('public.tag_value', INTERVAL '2 days')` только после сравнения на копии. Новый размер применяется к будущим чанкам. [Настройка интервала](https://www.tigerdata.com/docs/build/performance-optimization/improve-hypertable-performance)
- Сравните задержку каждого Historian до и после сжатия. Страница «Копирование» и `/api/status?source=main` показывают состояние рабочего задания. Используйте также штатную задержку источника `lag_s`, период опроса и реальные времена появления измерений. Для проверки границ скопированного архива можно выполнить SQL ниже. `synced_until` показывает, до какого момента проверено окно, а задержку появления конкретного измерения оценивайте по самому измерению и его времени загрузки. Увеличьте возраст сжатия, если вы регулярно заменяете значения в более старых интервалах или долго догружаете историю. Параметр `config` задачи показывает действующий возраст сжатия. Менять политику следует в окно обслуживания и проверять, что для `tag_value` осталась одна политика. [Управление задачами](https://www.tigerdata.com/docs/reference/timescaledb/jobs-automation/alter_job)
- Если длинные Grafana-графики остаются медленными, рассмотрите непрерывные агрегаты по часу или дню для выбранных панелей и задайте часовую зону для границ суток. Для взвешиваний сохраняйте исходные события. При подготовке агрегата для перевеса сначала суммируйте по каждому взвешиванию `value - 28`, `greatest(value - 28, 0)` и `greatest(28 - value, 0)`, учитывая качество и число значений. Это позволит раздельно показывать баланс, перевес и недовес. Добавление автоматического удаления истории требует отдельного решения по сроку хранения, резервным копиям и поведению агрегатов при удалении исходных данных. [Непрерывные агрегаты](https://www.tigerdata.com/docs/build/continuous-aggregates/refresh-policies)

```sql
SELECT t.source_id, count(*) AS active_tags,
       min(s.synced_until) AS oldest_watermark,
       max(s.synced_until) AS newest_watermark,
       round(extract(epoch FROM now() - min(s.synced_until))) AS oldest_watermark_age_s
FROM public.tag AS t
LEFT JOIN public.tag_sync AS s USING (tag_id)
WHERE t.active
GROUP BY t.source_id ORDER BY t.source_id;
```

Чтобы проверить увеличение срока сжатия, сначала на копии найдите действующую политику в `timescaledb_information.jobs`. Остановите приложение и дождитесь завершения задачи, если она выполняется. Для политики, созданной текущей версией приложения, пример замены на 14 дней выглядит так:

```sql
BEGIN;
SELECT remove_compression_policy('public.tag_value');
SELECT add_compression_policy('public.tag_value', INTERVAL '14 days');
COMMIT;
```

После запуска приложения проверьте, что в `config` задачи сохранилось `14 days`. При старте приложение запрашивает создание политики с `if_not_exists => TRUE`, поэтому существующая политика сохраняется. Изменение срока влияет на будущую работу задачи. Уже сжатые чанки остаются сжатыми. [Политика сжатия](https://github.com/timescale/docs/blob/latest/api/compression/add_compression_policy.md)

### Дополнительные модули

- **`pg_stat_statements`.** Начните с него, если нужно найти дорогие запросы приложения и Grafana. Проверьте `pg_stat_statements.dll` и `pg_stat_statements.control` в каталогах `pg_config`. Добавьте `pg_stat_statements` к `shared_preload_libraries`, перезапустите PostgreSQL и выполните SQL ниже в `historian` под администратором базы. Снимайте статистику после характерного периода работы. `shared_blks_read` считает чтения через буферный менеджер PostgreSQL, включая чтения из кеша ОС. [pg_stat_statements](https://www.postgresql.org/docs/16/pgstatstatements.html)
- **`timescaledb-tune`.** Если инструмент есть в вашем выпуске, сначала выполните на копии `& 'D:\Installers\timescaledb\timescaledb-tune.exe' --conf-path (Join-Path $trialData 'postgresql.conf') --dry-run`. Оцените предлагаемые настройки памяти, WAL и фоновых процессов с учётом других программ на ПК. Меняйте по одному параметру с повторным замером той же нагрузки. [timescaledb-tune](https://github.com/timescale/timescaledb-tune)
- **TimescaleDB Toolkit.** Имеет смысл при отдельной потребности в специализированных расчётах по счётчикам, приближённых процентилях и временных взвешенных статистиках. Для текущих графиков, накопительных сумм и календарной агрегации достаточно функций приложения и SQL. Перед внедрением Toolkit проверьте наличие поддерживаемой сборки для целевой платформы. [TimescaleDB Toolkit](https://github.com/timescale/timescaledb-toolkit)

```sql
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
SELECT calls, round(total_exec_time::numeric, 1) AS total_ms,
       round(mean_exec_time::numeric, 1) AS mean_ms,
       shared_blks_read, left(query, 200) AS query
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC LIMIT 15;
```

## 6. Резервные копии после перехода

Продолжайте сохранять **всю** базу `historian` через `pg_dump -Fc`. Записывайте `SELECT version()` и версию `timescaledb` из `pg_extension`. Храните совместимый пакет расширения рядом с инструкцией восстановления, а `.env`, дашборды и настройки Grafana — в защищённом резервном хранилище. Проверяйте восстановление на отдельном экземпляре.

При восстановлении дампа с TimescaleDB установите тот же выпуск расширения на совместимом PostgreSQL и включите preload. В пустой целевой базе под администратором выполните `CREATE EXTENSION timescaledb`, затем `SELECT timescaledb_pre_restore();`. Выйдите из `psql` и выполните `pg_restore --exit-on-error` с параметрами целевой базы **без `-j`**. После успешного восстановления подключитесь заново и выполните `SELECT timescaledb_post_restore();`. Проверьте гипертаблицы, фоновые задачи, права пользователей и чтение Grafana. Документация поставщика описывает этот порядок и для сжатых чанков. [Резервное копирование и восстановление TimescaleDB](https://www.tigerdata.com/docs/deploy/self-hosted/backup-and-restore/logical-backup)

Обычный архив обновления приложения сохраняет `runtime\pgsql` и `data`. При замене всего комплекта или обновлении PostgreSQL сначала проверьте совместимость расширения и отрепетируйте обновление. Сохраните комплект с версией PostgreSQL и расширения, которые реально читают ваши данные.

## 7. Что проверить при сбое

| Симптом | Проверка |
| --- | --- |
| `pg_available_extensions` не возвращает TimescaleDB | Проверьте, куда указывает `pg_config --sharedir`, куда установлен `timescaledb.control` и к какому порту подключён `psql`. |
| PostgreSQL не стартует после изменения preload | Откройте `data\postgres.log`. Сверьте `pg_config --pkglibdir`, наличие TimescaleDB DLL, x64, совместимость с вашим PostgreSQL и зависимости OpenSSL и Visual C++. |
| `CREATE EXTENSION` требует preload | Сверьте `SHOW config_file`, `SHOW shared_preload_libraries` и `SHOW data_directory`. После исправления перезапустите именно этот кластер. |
| Расширение есть, гипертаблица отсутствует | Проверьте журнал первого запуска и результат команды `create_hypertable` на копии. Для рабочей базы используйте резервную копию и согласованное окно миграции. |
| Гипертаблица есть, сжатых чанков пока нет | Проверьте версию и редакцию расширения, возраст чанков, наличие политики и последние запуски задачи. При ошибках запуска фоновых процессов проверьте `max_worker_processes`, `max_parallel_workers` и `timescaledb.max_background_workers` по [инструкции TimescaleDB](https://www.tigerdata.com/docs/deploy/self-hosted/troubleshooting). |
| SQL работает, в Grafana пусто | Проверьте адрес и порт источника Grafana, права `grafana_reader`, диапазон времени и доступность графиков в приложении. Графики из скриптов получают данные через приложение. |

## 8. Альтернативы для этой системы

| Вариант | Когда подходит и что потребуется |
| --- | --- |
| **TimescaleDB в переносном комплекте Windows** | Первый вариант для текущего развёртывания. Сохраняет `start.bat` и местное подключение приложения и Grafana. Нужен пакет расширения для конкретного выпуска PostgreSQL. |
| PostgreSQL с TimescaleDB как отдельная служба Windows | Подходит, когда ИТ обслуживает БД как службу или установщик требует стандартную установку. Для штатного запуска понадобится изменить загрузчик, чтобы он использовал внешний адрес БД, передавал его Grafana и не запускал собственный PostgreSQL. |
| PostgreSQL с TimescaleDB на отдельном Linux-сервере | Подходит при дефиците диска или памяти на Windows, либо при отсутствии нужного Windows-пакета. Приложение и PI OLEDB остаются на Windows. Для БД нужны доступ по сети, учётные записи, резервное копирование и поддержка внешнего подключения в загрузчике. |
| Сборка расширения из исходников | Запасной вариант при отсутствии совместимого Windows-пакета. Нужны заголовки PostgreSQL, поддерживаемые инструменты сборки, проверка ABI и своя процедура обновления. |
| Обычный PostgreSQL | Если расширение пока недоступно, начните со статистики autovacuum, размера таблицы и индексов и планов запросов. BRIN по времени полезен для широких диапазонов при хорошем соответствии физического порядка строк времени. Составной индекс `(tag_id, ts DESC)` остаётся основным для чтения отдельных тегов. Нативное секционирование по времени требует переделки схемы и управления секциями и само по себе не даёт колоночного сжатия истории. |

Для обычного PostgreSQL проверьте `n_live_tup`, `n_dead_tup`, `last_autovacuum` и `last_autoanalyze` в `pg_stat_user_tables` для `public.tag_value`. Для выборок используйте `EXPLAIN (ANALYZE, BUFFERS)` на репрезентативных запросах на чтение. Обычный `VACUUM` освобождает место для повторного использования внутри базы. `VACUUM FULL` переписывает таблицу, требует дополнительного диска и блокирует доступ, поэтому его рассматривают отдельно, если необходимо вернуть место файловой системе. [Обслуживание PostgreSQL](https://www.postgresql.org/docs/16/routine-vacuuming.html) · [BRIN](https://www.postgresql.org/docs/16/brin-intro.html) · [Секционирование](https://www.postgresql.org/docs/16/ddl-partitioning.html) · [Сборка TimescaleDB](https://github.com/timescale/timescaledb/blob/main/docs/BuildSource.md)
