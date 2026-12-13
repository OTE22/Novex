#!/bin/sh
# Installs Novex for the current macOS or Linux user, like the Claude Code and Codex installers:
#   curl -LsSf https://raw.githubusercontent.com/OTE22/Novex/main/scripts/install.sh | sh
# It installs uv if missing, Novex and NVIDIA SkillSpector as uv tools, then prepares ~/.novex.
set -eu
SOURCE="${NOVEX_SOURCE:-git+https://github.com/OTE22/Novex.git}"
if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$HOME/.local/bin:$PATH"
fi
echo "Installing Novex..."
uv tool install --python 3.12 --force "$SOURCE"
echo "Installing SkillSpector, which checks skills before they are added..."
uv tool install --python 3.13 git+https://github.com/NVIDIA/skillspector.git || \
  echo "SkillSpector did not install; novex skills add will refuse skills until it does." >&2
bin=$(uv tool dir --bin)
"$bin/novex" init
uv tool update-shell >/dev/null 2>&1 || echo "Add $bin to PATH to use novex in future terminals." >&2
echo "Done. Open a new terminal and run: novex web"
