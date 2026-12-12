# Installs Novex for the current Windows user, like the Claude Code and Codex installers:
#   irm https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.ps1 | iex
# It installs uv if missing, Novex and NVIDIA SkillSpector as uv tools, then prepares ~/.novex.
$ErrorActionPreference = "Stop"
$source = if ($env:NOVEX_SOURCE) { $env:NOVEX_SOURCE } else { "git+https://github.com/OTE22/Novex.git" }
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}
Write-Host "Installing Novex from $source ..."
uv tool install --python 3.12 --force $source
if ($LASTEXITCODE -ne 0) { throw "Novex did not install." }
Write-Host "Installing SkillSpector, which checks skills before they are added..."
uv tool install --python 3.13 git+https://github.com/NVIDIA/skillspector.git
if ($LASTEXITCODE -ne 0) { Write-Warning "SkillSpector did not install; novex skills add will refuse skills until it does." }
uv tool update-shell | Out-Null
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
novex init
Write-Host "Done. Open a new terminal and run: novex web"
