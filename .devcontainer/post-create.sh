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

# 3. Install pinned Eidos CLI tool (matches CI drift gate and service images)
echo "==> Installing pinned eidos-ai==1.4.0 CLI via uv tool..."
uv tool install --force --python 3.14 eidos-ai==1.4.0

# 4. Install pinned kubeconform v0.8.0 (Kubernetes & Helm manifest schema validator)
KUBECONFORM_VERSION="v0.8.0"
if ! command -v kubeconform >/dev/null 2>&1 || ! kubeconform -v 2>/dev/null | grep -Fqx "${KUBECONFORM_VERSION}"; then
  echo "==> Installing pinned kubeconform ${KUBECONFORM_VERSION} into \$HOME/.local/bin..."
  case "$(uname -m)" in
    x86_64 | amd64)
      KUBECONFORM_ARCH="amd64"
      KUBECONFORM_SHA256="9bc2bffbf71f261128533edaf912153948b7ff238f9a531ae6d34466ec287883"
      ;;
    aarch64 | arm64)
      KUBECONFORM_ARCH="arm64"
      KUBECONFORM_SHA256="1f53fc8e81258197a35e8603054162a5af1de8c5af13746c71ab680d9534ed87"
      ;;
    *)
      echo "Unsupported architecture for kubeconform: $(uname -m)" >&2
      exit 1
      ;;
  esac
  mkdir -p "$HOME/.local/bin"
  tmp_kc="$(mktemp -d)"
  trap 'rm -rf "$tmp_kc"' EXIT
  curl -fsSL -o "${tmp_kc}/kubeconform.tar.gz" \
    "https://github.com/yannh/kubeconform/releases/download/${KUBECONFORM_VERSION}/kubeconform-linux-${KUBECONFORM_ARCH}.tar.gz"
  printf '%s  %s\n' "${KUBECONFORM_SHA256}" "${tmp_kc}/kubeconform.tar.gz" | sha256sum -c -
  tar -xzf "${tmp_kc}/kubeconform.tar.gz" -C "${tmp_kc}" kubeconform
  install -m 0755 "${tmp_kc}/kubeconform" "$HOME/.local/bin/kubeconform"
  rm -rf "${tmp_kc}"
  trap - EXIT
fi

# 5. Install Web Console frontend dependencies via pnpm
if [ -d "apps/web-console" ] && command -v pnpm >/dev/null 2>&1; then
  echo "==> Installing Web Console frontend dependencies via pnpm..."
  (cd apps/web-console && pnpm install --frozen-lockfile)
fi

# 6. Install git hooks via prek
if [ -f "prek.toml" ] && command -v prek >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
  echo "==> Installing git hooks via prek..."
  prek install || true
fi

# 7. Clone companion eidos repository for reference (gitignored)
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

# 8. Validate Eidos living specifications
if command -v eidos >/dev/null 2>&1; then
  echo "==> Validating Eidos living specifications..."
  eidos validate eidos --fail-on-warnings || true
fi

echo "========================================================"
echo "Eidos Factory Dev Container Ready!"
echo "   - uv:          $(uv --version)"
echo "   - python:      $(.venv/bin/python --version 2>/dev/null || echo 'not installed')"
echo "   - eidos:       $(eidos --version 2>/dev/null || echo 'not on PATH')"
echo "   - node:        $(node --version 2>/dev/null || echo 'not on PATH')"
echo "   - pnpm:        $(pnpm --version 2>/dev/null || echo 'not on PATH')"
echo "   - prek:        $(prek --version 2>/dev/null || echo 'not on PATH')"
echo "   - docker:      $(docker --version 2>/dev/null || echo 'not on PATH')"
echo "   - kubectl:     $(kubectl version --client 2>/dev/null | head -n 1 || echo 'not on PATH')"
echo "   - helm:        $(helm version --short 2>/dev/null || echo 'not on PATH')"
echo "   - kubeconform: $(kubeconform -v 2>/dev/null || echo 'not on PATH')"
echo "   - companion:   $([ -e "${COMPANION_EIDOS_DIR}/.git" ] && echo "${COMPANION_EIDOS_DIR}" || echo 'not cloned')"
echo "========================================================"
