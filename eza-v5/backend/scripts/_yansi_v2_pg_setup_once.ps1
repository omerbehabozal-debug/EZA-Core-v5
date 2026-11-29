# One-shot interactive setup for disposable yansi_v2_test DB.
# Uses Windows credential UI. Does not print secrets. Does not drop existing DBs.
$ErrorActionPreference = 'Stop'
$psql = 'C:\Program Files\PostgreSQL\15\bin\psql.exe'
$sessionFile = Join-Path $env:TEMP 'yansi_v2_pg_test_session.clixml'
$statusFile = Join-Path $env:TEMP 'yansi_v2_pg_setup_status.txt'

function Write-Status([string]$msg) {
    Add-Content -Path $statusFile -Value $msg -Encoding utf8
    Write-Host $msg
}

Set-Content -Path $statusFile -Value 'STARTED' -Encoding utf8
Write-Host ''
Write-Host '=== biligN yansi_v2_test kurulumu ==='
Write-Host 'Mevcut veritabanlari SILINMEZ.'
Write-Host 'Acilan pencerede yerel PostgreSQL "postgres" kullanici parolasini girin.'
Write-Host ''

try {
    $cred = Get-Credential -UserName 'postgres' -Message 'Yerel PostgreSQL 15 (postgres) parolasi — yansi_v2_test kurulumu. Mevcut DB silinmez.'
} catch {
    Write-Status 'CRED_UI_CANCELLED'
    exit 2
}
if ($null -eq $cred) {
    Write-Status 'CRED_UI_CANCELLED'
    exit 2
}

$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($cred.Password)
try {
    $adminPass = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) | Out-Null
}
if ([string]::IsNullOrEmpty($adminPass)) {
    Write-Status 'AUTH_EMPTY'
    exit 2
}

$env:PGPASSWORD = $adminPass
$env:PGCONNECT_TIMEOUT = '10'
$probe = & $psql -h 127.0.0.1 -p 5432 -U postgres -d postgres -w -tAc "SELECT current_user" 2>&1
if ($LASTEXITCODE -ne 0) {
    $adminPass = $null
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
    Write-Status 'AUTH_FAILED'
    Write-Host 'Baglanti basarisiz.'
    Start-Sleep -Seconds 4
    exit 3
}
Write-Status ('AUTH_OK user=' + ($probe | Out-String).Trim())

$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$bytes = New-Object byte[] 24
$rng.GetBytes($bytes)
$testPass = ([Convert]::ToBase64String($bytes) -replace '[+/=]', 'x')

$createRole = @"
DO `$`$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'yansi_v2_tester') THEN
    CREATE ROLE yansi_v2_tester LOGIN PASSWORD '$testPass';
  ELSE
    ALTER ROLE yansi_v2_tester WITH LOGIN PASSWORD '$testPass';
  END IF;
END`$`$;
"@
& $psql -h 127.0.0.1 -p 5432 -U postgres -d postgres -w -v ON_ERROR_STOP=1 -c $createRole | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Status 'ROLE_FAIL'
    Start-Sleep -Seconds 4
    exit 4
}
Write-Status 'ROLE_OK'

$dbExists = ((& $psql -h 127.0.0.1 -p 5432 -U postgres -d postgres -w -tAc "SELECT 1 FROM pg_database WHERE datname='yansi_v2_test'") | Out-String).Trim()
if ($dbExists -ne '1') {
    & $psql -h 127.0.0.1 -p 5432 -U postgres -d postgres -w -v ON_ERROR_STOP=1 -c "CREATE DATABASE yansi_v2_test OWNER yansi_v2_tester" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Status 'DB_CREATE_FAIL'
        Start-Sleep -Seconds 4
        exit 5
    }
    Write-Status 'DB_CREATED'
} else {
    Write-Status 'DB_EXISTS'
}

& $psql -h 127.0.0.1 -p 5432 -U postgres -d yansi_v2_test -w -v ON_ERROR_STOP=1 -c "GRANT ALL ON SCHEMA public TO yansi_v2_tester; ALTER SCHEMA public OWNER TO yansi_v2_tester; GRANT CREATE ON SCHEMA public TO yansi_v2_tester;" | Out-Null

$adminPass = $null
Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
$env:PGPASSWORD = $testPass
$escaped = [uri]::EscapeDataString($testPass)
$url = "postgresql+asyncpg://yansi_v2_tester:${escaped}@127.0.0.1:5432/yansi_v2_test"

$check = & $psql -h 127.0.0.1 -p 5432 -U yansi_v2_tester -d yansi_v2_test -w -tAc "SELECT current_user || '|' || current_database()" 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Status 'TEST_ROLE_AUTH_FAIL'
    Start-Sleep -Seconds 4
    exit 6
}
Write-Status ('TEST_ROLE_OK ' + ($check | Out-String).Trim())
Write-Status 'URL_MASKED=postgresql+asyncpg://yansi_v2_tester:***@127.0.0.1:5432/yansi_v2_test'

@{
    BILIGN_YANSI_V2_PG_TEST_URL = $url
    PGPASSWORD = $testPass
} | Export-Clixml -Path $sessionFile

Write-Status ("SESSION_FILE=" + $sessionFile)
Write-Status 'SETUP_OK'
Write-Host ''
Write-Host 'Kurulum tamam. Bu pencere 3 sn icinde kapanacak.'
Start-Sleep -Seconds 3
