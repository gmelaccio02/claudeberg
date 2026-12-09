#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
SKILL_TARGET="${HOME}/.claude/skills/claudeberg"

AUTO_YES=0
LINK_SKILL=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [--yes] [--skill-link] [--help]

Options:
  --yes, -y      Overwrite existing differing symlinks/files without prompting
  --skill-link   Link this repository into ~/.claude/skills/claudeberg
  --help, -h     Show this help message
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --yes|-y)
      AUTO_YES=1
      ;;
    --skill-link)
      LINK_SKILL=1
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

# 1. Check Python >= 3.10
if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required (>= 3.10) but was not found in PATH." >&2
  exit 1
fi

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  PY_VER="$(python3 --version 2>&1 || true)"
  echo "Error: Python >= 3.10 is required (found: ${PY_VER})." >&2
  exit 1
fi
echo "[ok] $(python3 --version)"

# 2. Initialize config.json from config.example.json if missing (never overwrite)
if [ -f "${ROOT_DIR}/config.json" ]; then
  echo "[ok] config.json already exists (untouched)"
elif [ -f "${ROOT_DIR}/config.example.json" ]; then
  run_init=0
  if [ "$AUTO_YES" -eq 0 ] && [ -t 0 ]; then
    reply=""
    read -r -p "config.json missing. Run 'regista init' wizard? [y/N] " reply
    case "$reply" in
      [yY]|[yY][eE][sS]) run_init=1 ;;
    esac
  fi
  if [ "$run_init" -eq 1 ]; then
    python3 "${ROOT_DIR}/scripts/regista.py" init
  else
    cp "${ROOT_DIR}/config.example.json" "${ROOT_DIR}/config.json"
    chmod 600 "${ROOT_DIR}/config.json" || true
    echo "[created] config.json from config.example.json"
  fi
else
  echo "[warn] config.example.json not found; skipping config.json creation"
fi

# Helper: idempotent symlink creation with confirmation when target differs
create_symlink() {
  local src="$1"
  local dest="$2"

  if [ -L "$dest" ]; then
    local current
    current="$(readlink "$dest" || true)"
    if [ "$current" = "$src" ]; then
      echo "[ok] ${dest} -> ${src}"
      return 0
    fi
  fi

  if [ -e "$dest" ] || [ -L "$dest" ]; then
    if [ "$AUTO_YES" -eq 0 ]; then
      local reply=""
      read -r -p "Destination ${dest} already exists and differs. Replace? [y/N] " reply
      case "$reply" in
        [yY]|[yY][eE][sS]) ;;
        *)
          echo "[skip] ${dest}"
          return 0
          ;;
      esac
    fi
    rm -rf "$dest"
  fi

  ln -s "$src" "$dest"
  echo "[linked] ${dest} -> ${src}"
}

# 3. Link CLI wrappers into ~/.local/bin
mkdir -p "$BIN_DIR"
for cmd in regista worker operaio-agy qwen-locale regista-promemoria; do
  src="${ROOT_DIR}/bin/${cmd}"
  if [ ! -e "$src" ]; then
    echo "[warn] ${src} does not exist yet; creating symlink anyway"
  fi
  create_symlink "$src" "${BIN_DIR}/${cmd}"
done

# 4. Optional skill directory symlink
if [ "$LINK_SKILL" -eq 1 ]; then
  mkdir -p "$(dirname "$SKILL_TARGET")"
  real_root="$(cd "$ROOT_DIR" && pwd -P)"
  if [ -d "$SKILL_TARGET" ] && [ ! -L "$SKILL_TARGET" ]; then
    real_target="$(cd "$SKILL_TARGET" && pwd -P)"
    if [ "$real_root" = "$real_target" ]; then
      echo "[ok] Skill directory is already at ${SKILL_TARGET}"
    else
      create_symlink "$ROOT_DIR" "$SKILL_TARGET"
    fi
  else
    create_symlink "$ROOT_DIR" "$SKILL_TARGET"
  fi
fi

# 5. Next steps
echo ""
echo "Installation complete. Next steps:"
case ":${PATH}:" in
  *":${BIN_DIR}:"*) ;;
  *)
    echo "  export PATH=\"${BIN_DIR}:\$PATH\"   # add to your shell profile"
    ;;
esac
echo "  regista status"
echo "  regista route --demo --category codice --rubric 0,0,0"
echo "  regista init    # interactive configuration wizard"
echo "  regista setup   # configure hooks and integrations"
