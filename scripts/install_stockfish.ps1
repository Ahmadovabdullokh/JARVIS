# Устанавливает шахматный движок Stockfish в data\engines для
# шахматного агента JARVIS (инструменты chess_start / chess_move).
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root "data\engines"
$target = Join-Path $dest "stockfish"
$url = "https://github.com/official-stockfish/Stockfish/releases/download/sf_19/stockfish-windows-x86-64-universal.zip"
$zip = Join-Path $dest "stockfish.zip"

New-Item -ItemType Directory -Force -Path $dest | Out-Null
Write-Host "Скачиваю Stockfish 19 (~80 МБ)..."
if (Get-Command curl.exe -ErrorAction SilentlyContinue) {
    & curl.exe -L --fail --silent --show-error -o $zip $url
} else {
    Invoke-WebRequest -Uri $url -OutFile $zip
}
if (Test-Path $target) {
    Remove-Item -Recurse -Force $target
}
Expand-Archive -Path $zip -DestinationPath $target -Force
Remove-Item -Force $zip
$exe = Get-ChildItem $target -Recurse -Filter "stockfish*.exe" |
    Select-Object -First 1
if (-not $exe) {
    throw "stockfish*.exe не найден в архиве."
}
Write-Host "Stockfish установлен: $($exe.FullName)"
