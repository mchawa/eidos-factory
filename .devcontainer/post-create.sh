#!/usr/bin/env bash
set -euo pipefail

echo "========================================================"
echo "Initializing Eidos Factory Dev Container Environment..."
echo "========================================================"

export PATH="$HOME/.local/bin:$PATH"

# 1. Install Python 3.14 via uv
echo "==> Ensuring Python 3.14 via uv..."
uv python install --default 3.14

# 2. Sync locked Python workspace (packages/*, apps/*) plus dev and docs groups
echo "==> Syncing eidos-factory Python workspace with Python 3.14..."
uv sync --locked --all-groups

# 3. Install pinned Eidos CLI tool (matches CI drift gate and sandbox image)
echo "==> Installing pinned eidos-ai==1.2.0 CLI via uv tool..."
uv tool install --force --python 3.14 eidos-ai==1.2.0

# 4. Install Operator Console frontend dependencies via pnpm
if [ -d "apps/console" ] && command -v pnpm >/dev/null 2>&1; then
  echo "==> Installing Operator Console frontend dependencies via pnpm..."
  (cd apps/console && pnpm install --frozen-lockfile)
fi

# 5. Install git hooks via prek
if [ -f "prek.toml" ] && command -v prek >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
  echo "==> Installing git hooks via prek..."
  prek install || true
fi

# 6. Clone companion eidos repository for reference (gitignored)
COMPANION_EIDOS_DIR=".companion_repos/eidos"
COMPANION_EIDOS_URL="https://github.com/mchawa/eidos.git"
if [ -e "${COMPANION_EIDOS_DIR}/.git" ]; then
  echo "==> Companion repo ${COMPANION_EIDOS_DIR} already present; skipping clone."
elif [ -e "${COMPANION_EIDOS_DIR}" ]; then
  echo "==> Warning: ${COMPANION_EIDOS_DIR} exists but is not a git repo; skipping clone."
elif command -v git >/dev/null 2>&1; then
  echo "==> Cloning companion repo ${COMPANION_EIDOS_URL} into ${COMPANION_EIDOS_DIR}..."
  mkdir -p .companion_repos
  git clone "${COMPANION_EIDOS_URL}" "${COMPANION_EIDOS_DIR}" || \
    echo "==> Warning: failed to clone ${COMPANION_EIDOS_DIR} (continuing)."
fi

# 7. Validate factory.yaml and Eidos living specifications
if [ -x ".venv/bin/eidos-factory" ]; then
  echo "==> Validating factory.yaml..."
  .venv/bin/eidos-factory config validate factory.yaml || true
fi
if command -v eidos >/dev/null 2>&1; then
  echo "==> Validating Eidos living specifications..."
  eidos validate eidos --fail-on-warnings || true
fi

echo "========================================================"
echo "Eidos Factory Dev Container Ready!"
echo "   - uv:     $(uv --version)"
echo "   - python: $(.venv/bin/python --version 2>/dev/null || echo 'not installed')"
echo "   - eidos:  $(eidos --version 2>/dev/null || echo 'not on PATH')"
echo "   - node:   $(node --version 2>/dev/null || echo 'not on PATH')"
echo "   - pnpm:   $(pnpm --version 2>/dev/null || echo 'not on PATH')"
echo "   - prek:   $(prek --version 2>/dev/null || echo 'not on PATH')"
echo "   - docker: $(docker --version 2>/dev/null || echo 'not on PATH')"
echo "   - companion: $([ -e "${COMPANION_EIDOS_DIR}/.git" ] && echo "${COMPANION_EIDOS_DIR}" || echo 'not cloned')"
echo "========================================================"
