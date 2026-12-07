param(
    [string]$Chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe",
    [string]$PythonImage = "python:3.12-slim"
)
$ErrorActionPreference = "Stop"
$run = [guid]::NewGuid().ToString("N")
$pg = "voice-harness-pg-$run"
$redis = "voice-harness-redis-$run"
$pw = [guid]::NewGuid().ToString("N")
$root = Split-Path $PSScriptRoot -Parent
$originalEnv = @{}
foreach ($key in "HARNESS_TEST_PG","HARNESS_TEST_REDIS","HARNESS_TEST_CHROME","HARNESS_TEST_DOCKER_IMAGE") {
    $originalEnv[$key] = [Environment]::GetEnvironmentVariable($key)
}
Push-Location $root
try {
    docker run --rm -d --name $pg -p "127.0.0.1::5432" -e "POSTGRES_PASSWORD=$pw" postgres:16-alpine | Out-Null
    if ($LASTEXITCODE) { throw "PostgreSQL container failed" }
    docker run --rm -d --name $redis -p "127.0.0.1::6379" redis:7-alpine | Out-Null
    if ($LASTEXITCODE) { throw "Redis container failed" }
    for ($i=0; $i -lt 30; $i++) {
        docker exec $pg pg_isready -h 127.0.0.1 -U postgres | Out-Null
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }
    $pgPort = (docker port $pg 5432/tcp).Split(':')[-1]
    $redisPort = (docker port $redis 6379/tcp).Split(':')[-1]
    $env:HARNESS_TEST_PG = "postgresql://postgres:$pw@127.0.0.1:$pgPort/postgres"
    $env:HARNESS_TEST_REDIS = "redis://127.0.0.1:$redisPort/0"
    $env:HARNESS_TEST_CHROME = $Chrome
    $env:HARNESS_TEST_DOCKER_IMAGE = $PythonImage
    uv run --all-extras --frozen pytest -q --tb=short --basetemp ".pytest_cache/run-$run"
    $result = $LASTEXITCODE
} finally {
    docker rm -f $pg $redis | Out-Null
    foreach ($key in $originalEnv.Keys) {
        [Environment]::SetEnvironmentVariable($key,$originalEnv[$key])
    }
    Pop-Location
}
exit $result
