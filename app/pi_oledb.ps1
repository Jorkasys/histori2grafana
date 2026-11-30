# Local JSON-lines bridge to the PI provider registered on this Windows host.
# No credentials appear in command-line arguments. Only the application's fixed
# SELECT queries are issued, using the Windows identity of the current process.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$encoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $encoding
[Console]::OutputEncoding = $encoding
$culture = [Globalization.CultureInfo]::InvariantCulture

function Send-Reply($reply) {
    [Console]::WriteLine((ConvertTo-Json -InputObject $reply -Depth 5 -Compress))
}

function Convert-Cell($value) {
    if ($value -is [DateTime]) {
        return [DateTime]::SpecifyKind($value, [DateTimeKind]::Utc).ToString('o', $culture)
    }
    if ($value -is [DateTimeOffset]) { return $value.ToUniversalTime().ToString('o', $culture) }
    if ($value -is [Guid]) { return $value.ToString('D') }
    if ($value -is [double] -or $value -is [single]) {
        if ([double]::IsNaN($value) -or [double]::IsInfinity($value)) { return $null }
    }
    if ($value -is [DBNull]) { return $null }
    if ($value -is [string] -or $value -is [bool] -or $value -is [ValueType]) { return $value }
    return [string]$value
}

$connection = $null
try {
    $line = [Console]::ReadLine()
    if ($null -eq $line) { exit }
    $settings = ConvertFrom-Json -InputObject $line
    if ($settings.provider -notin @('PIOLEDB', 'PIOLEDBENT')) { throw 'Unsupported PI provider' }
    $builder = New-Object System.Data.OleDb.OleDbConnectionStringBuilder
    $builder.Provider = $settings.provider
    $builder['Data Source'] = [string]$settings.server
    $builder['Integrated Security'] = 'SSPI'
    $builder['Persist Security Info'] = $false
    $builder['Time Zone'] = 'UTC'
    $builder['Connect Timeout'] = 15
    if ($settings.provider -eq 'PIOLEDBENT') { $builder['Initial Catalog'] = [string]$settings.catalog }
    $connection = New-Object System.Data.OleDb.OleDbConnection($builder.ConnectionString)
    $connection.Open()
    Send-Reply @{ ok = $true }

    while ($null -ne ($line = [Console]::ReadLine())) {
        $command = $reader = $null
        try {
            $request = ConvertFrom-Json -InputObject $line
            if ($request.sql -notmatch '^\s*SELECT\s') { throw 'Expected a SELECT query' }
            $command = $connection.CreateCommand()
            $command.CommandText = $request.sql
            $command.CommandTimeout = 30
            $reader = $command.ExecuteReader()
            $rows = New-Object 'System.Collections.Generic.List[object]'
            $overflow = $false
            while ($reader.Read()) {
                if ($rows.Count -ge $request.limit) { $overflow = $true; break }
                $row = New-Object 'object[]' $reader.FieldCount
                for ($i = 0; $i -lt $row.Length; $i++) {
                    if (-not $reader.IsDBNull($i)) { $row[$i] = Convert-Cell ($reader.GetValue($i)) }
                }
                $rows.Add($row)
            }
            if ($overflow) { $command.Cancel() }
            $reader.Dispose()
            $reader = $null
            if ($overflow) { Send-Reply @{ overflow = $true } }
            else { Send-Reply @{ rows = $rows.ToArray() } }
        } catch {
            Send-Reply @{ error = $_.Exception.GetBaseException().Message }
        } finally {
            if ($null -ne $reader) { $reader.Dispose() }
            if ($null -ne $command) { $command.Dispose() }
        }
    }
} catch {
    Send-Reply @{ error = $_.Exception.GetBaseException().Message }
} finally {
    if ($null -ne $connection) { $connection.Dispose() }
}
