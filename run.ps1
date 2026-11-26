# Запуск постоянного цикла.
# Первый запуск создаёт виртуальное окружение и ставит зависимости.

param(
    [int]$Cycle = 0,
    [switch]$Once,
    [switch]$Headed
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $base = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $base) {
        $base = Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    }
    if (-not (Test-Path $base)) {
        throw "Python не найден. Установите Python 3.12 и повторите."
    }
    & $base -m venv .venv
    & $python -m pip install --quiet --upgrade pip
    & $python -m pip install --quiet -r requirements.txt
}

$argsList = @("-m", "parser", "serve")
if ($Once) { $argsList += "--once" }
if ($Cycle -gt 0) { $argsList += @("--cycle", $Cycle) }
if ($Headed) { $argsList += "--headed" }

& $python @argsList
