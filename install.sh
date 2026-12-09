#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# FORGE Collapse Transforms — Installer
#
# Deploys the hook directory to Flame's python path.
# No conda or pip needed — pure stdlib, runs in Flame's Python.
#
# Usage:
#   bash install.sh                         # interactive target selection
#   bash install.sh --global                # deploy to /opt/Autodesk/shared/python
#   bash install.sh --project /path/to/proj # deploy to a Flame project
#   bash install.sh --deploy-only           # redeploy to saved targets (fast)
#
# Deploy targets are saved in ~/.forge/collapse_xform_config.yaml
# and reused by --deploy-only. Targets are cumulative.
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK_NAME="forge_collapse_xform"
SHARED_PYTHON_DIR="/opt/Autodesk/shared/python"
CONFIG_DIR="$HOME/.forge"
CONFIG_FILE="$CONFIG_DIR/collapse_xform_config.yaml"

# Files/dirs to deploy (relative to SCRIPT_DIR)
DEPLOY_ITEMS=(
    "__init__.py"
    "scripts/__init__.py"
    "scripts/forge_collapse_xform.py"
    "scripts/parsers.py"
    "scripts/action_builder.py"
    "scripts/axis_flatten.py"
    "version/version.py"
)

# ── Colours ────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'
CYAN='\033[0;36m'; NC='\033[0m'

ok()   { echo -e "  ${GREEN}OK${NC}  $*"; }
warn() { echo -e "  ${YELLOW}!!${NC}  $*"; }
err()  { echo -e "  ${RED}ERR${NC} $*"; }
info() { echo -e "  ${CYAN}--${NC}  $*"; }

# ── Parse args ─────────────────────────────────────────────────────
PROJECT_PATHS=()
DEPLOY_GLOBAL=""
DEPLOY_ONLY=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --project)      PROJECT_PATHS+=("$2");  shift 2 ;;
        --global)       DEPLOY_GLOBAL="yes";    shift ;;
        --deploy-only)  DEPLOY_ONLY="yes";      shift ;;
        -h|--help)
            echo "Usage: bash install.sh [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --global          Deploy globally (/opt/Autodesk/shared/python)"
            echo "  --project PATH    Deploy to a Flame project (repeatable)"
            echo "  --deploy-only     Redeploy to saved targets (fast)"
            echo "  -h, --help        Show this help"
            echo ""
            echo "Deploy targets are saved in ~/.forge/collapse_xform_config.yaml"
            echo "and reused by --deploy-only."
            exit 0 ;;
        *)  echo "Unknown option: $1"; exit 1 ;;
    esac
done

echo ""
if [[ -n "$DEPLOY_ONLY" ]]; then
    echo -e "${CYAN}=== FORGE Collapse Transforms — Deploy ===${NC}"
else
    echo -e "${CYAN}=== FORGE Collapse Transforms — Install ===${NC}"
fi
echo ""

# ── Verify source files exist ─────────────────────────────────────
for item in "${DEPLOY_ITEMS[@]}"; do
    if [[ ! -f "$SCRIPT_DIR/$item" ]]; then
        err "Source file not found: $SCRIPT_DIR/$item"
        exit 1
    fi
done
ok "Source files verified"

# ── Config helpers ─────────────────────────────────────────────────
_read_config_list() {
    local key="$1"
    if [[ -f "$CONFIG_FILE" ]]; then
        sed -n "/^${key}:/,/^[^ ]/{ /^  - /p; }" "$CONFIG_FILE" | sed 's/^  - //'
    fi
}

_save_config() {
    mkdir -p "$CONFIG_DIR"
    cat > "$CONFIG_FILE" <<YAML
# forge-collapse-xform configuration — managed by install.sh
deploy_targets:
YAML
    for t in "$@"; do
        echo "  - $t" >> "$CONFIG_FILE"
    done
}

# ── Collect deploy targets ─────────────────────────────────────────
DEPLOY_TARGETS=()
while IFS= read -r line; do
    [[ -n "$line" ]] && DEPLOY_TARGETS+=("$line")
done < <(_read_config_list deploy_targets)

# Add global if requested
if [[ "$DEPLOY_GLOBAL" == "yes" ]]; then
    GLOBAL_DEST="$SHARED_PYTHON_DIR/$HOOK_NAME"
    if [[ ${#DEPLOY_TARGETS[@]} -eq 0 ]] || ! printf '%s\n' "${DEPLOY_TARGETS[@]}" | grep -qxF "$GLOBAL_DEST"; then
        DEPLOY_TARGETS+=("$GLOBAL_DEST")
    fi
fi

# Add project paths if requested
for pp in ${PROJECT_PATHS[@]+"${PROJECT_PATHS[@]}"}; do
    SETUPS_DIR="$pp/setups"
    if [[ ! -d "$SETUPS_DIR" ]]; then
        SETUPS_DIR="/System/Volumes/Data${pp}/setups"
    fi
    if [[ ! -d "$SETUPS_DIR" ]]; then
        err "Could not find setups directory for: $pp"
        exit 1
    fi
    # Deploy under forge_tools/ to match other FORGE hooks
    PROJ_DEST="$SETUPS_DIR/python/forge_tools/$HOOK_NAME"
    if [[ ${#DEPLOY_TARGETS[@]} -eq 0 ]] || ! printf '%s\n' "${DEPLOY_TARGETS[@]}" | grep -qxF "$PROJ_DEST"; then
        DEPLOY_TARGETS+=("$PROJ_DEST")
    fi
done

# Interactive target selection if none specified
if [[ ${#DEPLOY_TARGETS[@]} -eq 0 && -z "$DEPLOY_ONLY" ]]; then
    echo ""
    read -rp "  Deploy globally to $SHARED_PYTHON_DIR? [Y/n]: " DEPLOY_GLOBAL_YN
    if [[ ! "$DEPLOY_GLOBAL_YN" =~ ^[Nn]$ ]]; then
        read -rp "  Deploy path [$SHARED_PYTHON_DIR]: " CUSTOM_SHARED
        CUSTOM_SHARED="${CUSTOM_SHARED:-$SHARED_PYTHON_DIR}"
        DEPLOY_TARGETS+=("$CUSTOM_SHARED/$HOOK_NAME")
    fi

    echo ""
    read -rp "  Also deploy to a specific project? [y/N]: " ADD_PROJECT
    if [[ "$ADD_PROJECT" =~ ^[Yy]$ ]]; then
        read -rp "  Flame project path: " PP
        SD="$PP/setups"
        [[ ! -d "$SD" ]] && SD="/System/Volumes/Data${PP}/setups"
        if [[ -d "$SD" ]]; then
            DEPLOY_TARGETS+=("$SD/python/forge_tools/$HOOK_NAME")
        else
            err "Could not find setups directory for: $PP"
        fi
    fi
fi

# ── Deploy to all targets ─────────────────────────────────────────
echo ""
if [[ ${#DEPLOY_TARGETS[@]} -eq 0 ]]; then
    info "No deploy targets configured."
    echo ""
    echo "  To deploy later:"
    echo "    bash install.sh --deploy-only --global"
    echo "    bash install.sh --deploy-only --project /path/to/flame/project"
else
    echo -e "${CYAN}Deploying to ${#DEPLOY_TARGETS[@]} target(s)...${NC}"
    echo ""

    DEPLOY_OK=0
    DEPLOY_FAIL=0

    for dest in "${DEPLOY_TARGETS[@]}"; do
        # Create directory structure
        _do_mkdir() {
            mkdir -p "$1/scripts" "$1/version" 2>/dev/null || \
            sudo mkdir -p "$1/scripts" "$1/version" 2>/dev/null
        }
        _do_mkdir "$dest"

        # Copy all files
        COPY_OK=true
        for item in "${DEPLOY_ITEMS[@]}"; do
            src="$SCRIPT_DIR/$item"
            dst="$dest/$item"
            if ! cp "$src" "$dst" 2>/dev/null && ! sudo cp "$src" "$dst" 2>/dev/null; then
                err "  Failed to copy $item to $dest"
                COPY_OK=false
            fi
        done

        if $COPY_OK; then
            # Clear pycache at target
            find "$dest" -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

            # Verify key file matches source
            if diff -q "$SCRIPT_DIR/scripts/forge_collapse_xform.py" "$dest/scripts/forge_collapse_xform.py" &>/dev/null; then
                ok "$dest"
                DEPLOY_OK=$((DEPLOY_OK + 1))
            else
                err "$dest — file mismatch after copy!"
                DEPLOY_FAIL=$((DEPLOY_FAIL + 1))
            fi
        else
            DEPLOY_FAIL=$((DEPLOY_FAIL + 1))
        fi
    done

    echo ""
    if [[ $DEPLOY_FAIL -eq 0 ]]; then
        ok "All $DEPLOY_OK target(s) deployed and verified"
    else
        warn "$DEPLOY_OK deployed, $DEPLOY_FAIL failed"
    fi
fi

# ── Save config ────────────────────────────────────────────────────
_save_config "${DEPLOY_TARGETS[@]+"${DEPLOY_TARGETS[@]}"}"
info "Config saved: $CONFIG_FILE"

# ── Post-deploy instructions ──────────────────────────────────────
echo ""
echo -e "${CYAN}=== Post-deploy ===${NC}"
echo ""
echo "  Flame must reload the hook module. Choose one:"
echo ""
echo "  Option A — Restart Flame (safest)"
echo ""
echo "  Option B — Evict cached module via bridge:"
echo "    import sys; [sys.modules.pop(k) for k in list(sys.modules) if 'forge_collapse' in k]"
echo "    Then: Rescan Python Hooks"
echo ""

echo -e "${GREEN}=== Deploy complete ===${NC}"
echo ""
