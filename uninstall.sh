#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────
# FORGE Collapse Transforms — Uninstaller
#
# Removes deployed hooks from all known targets and cleans config.
# ──────────────────────────────────────────────────────────────────────
set -euo pipefail

HOOK_NAME="forge_collapse_xform"
CONFIG_DIR="$HOME/.forge"
CONFIG_FILE="$CONFIG_DIR/collapse_xform_config.yaml"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[0;33m'
CYAN='\033[0;36m'; NC='\033[0m'

ok()   { echo -e "  ${GREEN}OK${NC}  $*"; }
warn() { echo -e "  ${YELLOW}!!${NC}  $*"; }
err()  { echo -e "  ${RED}ERR${NC} $*"; }
info() { echo -e "  ${CYAN}--${NC}  $*"; }

echo ""
echo -e "${CYAN}=== FORGE Collapse Transforms — Uninstall ===${NC}"
echo ""

# ── Read saved deploy targets ─────────────────────────────────────
TARGETS=()
if [[ -f "$CONFIG_FILE" ]]; then
    while IFS= read -r line; do
        [[ -n "$line" ]] && TARGETS+=("$line")
    done < <(sed -n "/^deploy_targets:/,/^[^ ]/{ /^  - /p; }" "$CONFIG_FILE" | sed 's/^  - //')
fi

# ── Also scan common locations ────────────────────────────────────
SCAN_DIRS=(
    "/opt/Autodesk/shared/python"
)

# Scan mounted project volumes
for prefix in /mnt /Volumes /srv; do
    if [[ -d "$prefix" ]]; then
        for vol in "$prefix"/*/projects 2>/dev/null; do
            [[ -d "$vol" ]] || continue
            while IFS= read -r found; do
                TARGETS+=("$found")
            done < <(find "$vol" -path "*/python/$HOOK_NAME" -type d 2>/dev/null || true)
            while IFS= read -r found; do
                TARGETS+=("$found")
            done < <(find "$vol" -path "*/python/forge_tools/$HOOK_NAME" -type d 2>/dev/null || true)
        done
    fi
done

for sd in "${SCAN_DIRS[@]}"; do
    if [[ -d "$sd/$HOOK_NAME" ]]; then
        TARGETS+=("$sd/$HOOK_NAME")
    fi
done

# Deduplicate
UNIQUE_TARGETS=()
declare -A seen 2>/dev/null || true
for t in "${TARGETS[@]}"; do
    if [[ -z "${seen[$t]+x}" ]]; then
        seen[$t]=1
        UNIQUE_TARGETS+=("$t")
    fi
done

# ── Remove hooks ──────────────────────────────────────────────────
if [[ ${#UNIQUE_TARGETS[@]} -eq 0 ]]; then
    info "No deployed hooks found."
else
    echo "  Found ${#UNIQUE_TARGETS[@]} deployment(s):"
    for t in "${UNIQUE_TARGETS[@]}"; do
        echo "    $t"
    done
    echo ""
    read -rp "  Remove all? [y/N]: " CONFIRM
    if [[ "$CONFIRM" =~ ^[Yy]$ ]]; then
        for t in "${UNIQUE_TARGETS[@]}"; do
            if [[ -d "$t" ]]; then
                if rm -rf "$t" 2>/dev/null || sudo rm -rf "$t" 2>/dev/null; then
                    ok "Removed $t"
                else
                    err "Failed to remove $t"
                fi
            else
                info "Already gone: $t"
            fi
        done
    else
        info "Cancelled."
    fi
fi

# ── Clean config ──────────────────────────────────────────────────
if [[ -f "$CONFIG_FILE" ]]; then
    rm -f "$CONFIG_FILE"
    ok "Removed config: $CONFIG_FILE"
fi

echo ""
echo -e "${GREEN}=== Uninstall complete ===${NC}"
echo ""
echo "  Restart Flame or evict cached module:"
echo "    import sys; [sys.modules.pop(k) for k in list(sys.modules) if 'forge_collapse' in k]"
echo "    Then: Rescan Python Hooks"
echo ""
