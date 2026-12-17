#!/bin/bash
# Feint VPN Node in-place updater.
set -Eeuo pipefail
exec </dev/null

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

info()    { echo -e "${BLUE}ℹ${NC}  $*"; }
success() { echo -e "${GREEN}✓${NC}  $*"; }
warn()    { echo -e "${YELLOW}⚠${NC}  $*"; }
error()   { echo -e "${RED}✗${NC}  $*" >&2; }
die()     { error "$*"; exit 1; }
header()  { echo -e "\n${BOLD}${CYAN}$*${NC}\n"; }

INSTALL_DIR="/opt/vpn-node"
BRANCH=""
FORCE=false

usage() {
    cat <<EOF
Usage: $0 [--dir DIR] [--branch BRANCH] [--force]

  --dir DIR        Install directory (default: /opt/vpn-node)
  --branch BRANCH  Target branch (default: current branch)
  --force          Overwrite tracked local changes
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dir) [[ $# -ge 2 ]] || die "--dir requires a value"; INSTALL_DIR="$2"; shift 2 ;;
        --branch) [[ $# -ge 2 ]] || die "--branch requires a value"; BRANCH="$2"; shift 2 ;;
        --force) FORCE=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown argument: $1" ;;
    esac
done

[[ $EUID -eq 0 ]] || die "Run as root: sudo bash $0"
command -v git >/dev/null || die "git is required"
command -v docker >/dev/null || die "docker is required"
docker compose version >/dev/null || die "docker compose is required"
[[ -d "$INSTALL_DIR/.git" ]] || die "No installation found at $INSTALL_DIR"
[[ -f "$INSTALL_DIR/.env.local" ]] || die "Missing $INSTALL_DIR/.env.local"

cd "$INSTALL_DIR"
ENV_FILE="$INSTALL_DIR/.env.local"
source "$INSTALL_DIR/scripts/lib/ports.sh"
COMPOSE=(python3 "$INSTALL_DIR/scripts/cli.py" compose)
CONFIG_PATH="$(env_get CONFIG_PATH "$ENV_FILE" /opt/sing-box/config.json)"
VPN_RUNTIME="$(env_get VPN_RUNTIME "$ENV_FILE" sing-box)"
XRAY_CONFIG_PATH="$(env_get XRAY_CONFIG_PATH "$ENV_FILE" /opt/sing-box/xray.json)"

detect_branch() {
    git symbolic-ref --quiet --short HEAD 2>/dev/null \
        || git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null | sed 's|^origin/||' \
        || echo main
}

wait_for_status() {
    local scheme=http
    [[ "$(env_get API_USE_SSL "$ENV_FILE" true)" == true ]] && scheme=https
    local url secret
    url="${scheme}://127.0.0.1:$(env_get API_PORT "$ENV_FILE" 8337)/status"
    secret="$(env_get API_SECRET "$ENV_FILE")"
    for _ in {1..60}; do
        if curl -skf -H "X-API-Secret: ${secret}" "$url" \
            | grep -q '"status":"ok"'; then
            return 0
        fi
        sleep 1
    done
    return 1
}

restore_image() {
    local image_id="$1" image_ref="$2"
    [[ -n "$image_id" ]] || return 0
    if [[ "$image_ref" == *@* ]]; then
        docker image inspect "$image_ref" >/dev/null
    else
        docker tag "$image_id" "$image_ref"
    fi
}

rollback() {
    local status=$?
    trap - ERR
    trap 'error "Rollback incomplete; inspect $ENV_BACKUP, $CONFIG_BACKUP and $RULESET_BACKUP"' EXIT
    error "Update failed; restoring the previous deployment"
    git reset --hard "$OLD_COMMIT"
    if [[ ! -f deploy/docker-compose.yml ]]; then
        COMPOSE=(docker compose --env-file "$ENV_FILE" -f docker-compose.yml)
    fi
    install -m 600 -o 1000 -g 1000 "$ENV_BACKUP" "$ENV_FILE"
    restore_image "$OLD_NODE_IMAGE" "$NODE_IMAGE"
    restore_image "$OLD_RUNTIME_IMAGE" "$OLD_RUNTIME_REF"
    restore_image "$OLD_CERTBOT_IMAGE" certbot/certbot:latest
    restore_image "$OLD_RATHOLE_IMAGE" "$RATHOLE_IMAGE"
    "${COMPOSE[@]}" up -d --no-build --remove-orphans
    "${COMPOSE[@]}" cp "$CONFIG_BACKUP" "vpn-node-api:$CONFIG_PATH"
    "${COMPOSE[@]}" cp "$RULESET_BACKUP" "vpn-node-api:/opt/sing-box/geoip-ru.srs"
    "${COMPOSE[@]}" exec -T --user root vpn-node-api sh -c \
        "chown 1000:1000 '$CONFIG_PATH' && chmod 600 '$CONFIG_PATH' && chmod 644 /opt/sing-box/geoip-ru.srs" </dev/null
    prepare_runtime_config
    "${COMPOSE[@]}" restart sing-box
    wait_for_status
    trap - EXIT
    success "Previous deployment restored"
    exit "$status"
}

sync_template() {
    local helper=/tmp/feint-sync-singbox.py template=/tmp/feint-singbox-template.json
    local ruleset=/tmp/feint-geoip-ru.srs
    local template_name template_path
    template_name="$(env_get NODE_TEMPLATE "$ENV_FILE" default)"
    case "$template_name" in
        default) template_path="$INSTALL_DIR/templates/sing-box.json.tpl" ;;
        vless) template_path="$INSTALL_DIR/templates/vless.json.tpl" ;;
        hysteria2) template_path="$INSTALL_DIR/templates/hysteria2.json.tpl" ;;
        *) die "Unknown node template: $template_name" ;;
    esac
    curl --fail --silent --show-error --location \
        --header 'Accept: application/vnd.github.raw+json' \
        'https://api.github.com/repos/SagerNet/sing-geoip/contents/geoip-ru.srs?ref=rule-set' \
        --output "$ruleset"
    chmod 644 "$ruleset"
    "${COMPOSE[@]}" cp "$INSTALL_DIR/scripts/sync-singbox.py" "vpn-node-api:$helper"
    "${COMPOSE[@]}" cp "$template_path" "vpn-node-api:$template"
    "${COMPOSE[@]}" cp "$ruleset" "vpn-node-api:/opt/sing-box/geoip-ru.srs"
    rm -f "$ruleset"
    "${COMPOSE[@]}" exec -T vpn-node-api python "$helper" \
        "$template" "$CONFIG_PATH" </dev/null
    prepare_runtime_config
    "${COMPOSE[@]}" restart sing-box
}

prepare_runtime_config() {
    if [[ "$VPN_RUNTIME" == xray ]]; then
        "${COMPOSE[@]}" exec -T vpn-node-api python -m adapters.xray_config \
            "$CONFIG_PATH" "$XRAY_CONFIG_PATH" </dev/null
        "${COMPOSE[@]}" exec -T sing-box xray run -test \
            -config "$XRAY_CONFIG_PATH" </dev/null
    else
        "${COMPOSE[@]}" exec -T sing-box sing-box check \
            -c "$CONFIG_PATH" </dev/null
    fi
}

header "Feint VPN Node Update"

BRANCH="${BRANCH:-$(detect_branch)}"
if [[ -n "$(git status --porcelain --untracked-files=no)" && "$FORCE" != true ]]; then
    git status --short --untracked-files=no
    die "Tracked changes detected; use --force to overwrite them"
fi

"${COMPOSE[@]}" ps -q vpn-node-api | grep -q . \
    || die "vpn-node-api must be running before an update"

OLD_COMMIT="${FEINT_UPDATE_OLD_COMMIT:-$(git rev-parse HEAD)}"
info "Fetching origin/$BRANCH"
git fetch origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" --prune
git reset --hard "origin/$BRANCH"
if [[ "${FEINT_UPDATE_REEXEC:-0}" != 1 && "$(git rev-parse HEAD)" != "$OLD_COMMIT" ]]; then
    args=(--dir "$INSTALL_DIR" --branch "$BRANCH")
    [[ "$FORCE" == false ]] || args+=(--force)
    FEINT_UPDATE_REEXEC=1 FEINT_UPDATE_OLD_COMMIT="$OLD_COMMIT" \
        exec bash "$INSTALL_DIR/update.sh" "${args[@]}"
fi

ENV_BACKUP="$(mktemp "${ENV_FILE}.update.XXXXXX")"
CONFIG_BACKUP="$(mktemp "${ENV_FILE}.config.XXXXXX")"
RULESET_BACKUP="$(mktemp "${ENV_FILE}.ruleset.XXXXXX")"
cp "$ENV_FILE" "$ENV_BACKUP"
"${COMPOSE[@]}" exec -T vpn-node-api cat \
    "$CONFIG_PATH" > "$CONFIG_BACKUP"
"${COMPOSE[@]}" exec -T vpn-node-api cat \
    /opt/sing-box/geoip-ru.srs > "$RULESET_BACKUP"

NODE_IMAGE="$(env_get NODE_IMAGE "$ENV_FILE" ghcr.io/feint-vpn/feint-node:latest)"
SINGBOX_IMAGE="$(env_get SINGBOX_IMAGE "$ENV_FILE" ghcr.io/feint-vpn/feint-sing-box:v1.13.19-feint.2)"
XRAY_IMAGE="$(env_get XRAY_IMAGE "$ENV_FILE" ghcr.io/feint-vpn/feint-xray:v26.7.28-feint.1)"
RATHOLE_IMAGE="$(env_get RATHOLE_IMAGE "$ENV_FILE" ghcr.io/feint-vpn/feint-rathole:v0.5.0-feint.1)"
OLD_RUNTIME_REF="$(env_get VPN_RUNTIME_IMAGE "$ENV_FILE" "$SINGBOX_IMAGE")"
OLD_NODE_IMAGE="$("${COMPOSE[@]}" images -q vpn-node-api)"
OLD_RUNTIME_IMAGE="$("${COMPOSE[@]}" images -q sing-box)"
OLD_CERTBOT_IMAGE="$("${COMPOSE[@]}" images -q certbot)"
OLD_RATHOLE_IMAGE="$("${COMPOSE[@]}" images -q rathole)"
trap rollback ERR

if [[ "$VPN_RUNTIME" == xray && "$XRAY_IMAGE" == ghcr.io/xtls/xray-core:26.7.28 ]]; then
    XRAY_IMAGE=ghcr.io/feint-vpn/feint-xray:v26.7.28-feint.1
    [[ "$BRANCH" == main ]] || XRAY_IMAGE="ghcr.io/feint-vpn/feint-xray:${BRANCH//\//-}"
    env_set XRAY_IMAGE "$XRAY_IMAGE" "$ENV_FILE"
fi
env_set RATHOLE_IMAGE "$RATHOLE_IMAGE" "$ENV_FILE"
if [[ "$VPN_RUNTIME" == sing-box && ( "$SINGBOX_IMAGE" == ghcr.io/feint-vpn/feint-sing-box:v1.13.12-feint.1 || "$SINGBOX_IMAGE" == ghcr.io/feint-vpn/feint-sing-box:v1.13.19-feint.1 ) ]]; then
    SINGBOX_IMAGE=ghcr.io/feint-vpn/feint-sing-box:v1.13.19-feint.2
    [[ "$BRANCH" == main ]] || SINGBOX_IMAGE="ghcr.io/feint-vpn/feint-sing-box:${BRANCH//\//-}"
    env_set SINGBOX_IMAGE "$SINGBOX_IMAGE" "$ENV_FILE"
    env_set VPN_RUNTIME_IMAGE "$SINGBOX_IMAGE" "$ENV_FILE"
fi
VPN_RUNTIME_IMAGE="$(env_get VPN_RUNTIME_IMAGE "$ENV_FILE" "$SINGBOX_IMAGE")"
[[ "$VPN_RUNTIME" != xray ]] || VPN_RUNTIME_IMAGE="$XRAY_IMAGE"
env_set VPN_RUNTIME_IMAGE "$VPN_RUNTIME_IMAGE" "$ENV_FILE"
if [[ "$VPN_RUNTIME" == xray ]]; then
    env_set VPN_RUNTIME_CONTAINER_NAME xray "$ENV_FILE"
    env_set VPN_RUNTIME_COMMAND 'run -config /opt/sing-box/xray.json' "$ENV_FILE"
    env_set XRAY_CONFIG_PATH "$XRAY_CONFIG_PATH" "$ENV_FILE"
else
    env_set VPN_RUNTIME_CONTAINER_NAME sing-box "$ENV_FILE"
    env_set VPN_RUNTIME_COMMAND 'run -c /opt/sing-box/config.json' "$ENV_FILE"
fi

DOCKER_GID="$(getent group docker | cut -d: -f3)"
if [[ -z "$DOCKER_GID" ]]; then
    error "Could not determine docker group GID"
    false
fi
env_set DOCKER_GID "$DOCKER_GID" "$ENV_FILE"

info "Pulling service images"
"${COMPOSE[@]}" pull certbot sing-box vpn-node-api rathole

"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh certbot \
    -s -- "$(env_get SERVER_DOMAIN "$ENV_FILE")" < scripts/cert-permissions.sh

if [[ -z "$(env_get REALITY_PRIVATE_KEY "$ENV_FILE")" \
    || -z "$(env_get REALITY_PUBLIC_KEY "$ENV_FILE")" \
    || -z "$(env_get REALITY_SHORT_ID "$ENV_FILE")" ]]; then
    if [[ "$VPN_RUNTIME" == xray ]]; then
        REALITY_KEYS="$(docker run --rm "$XRAY_IMAGE" x25519)"
        REALITY_PRIVATE_KEY="$(sed -n 's/^PrivateKey: //p' <<< "$REALITY_KEYS")"
        REALITY_PUBLIC_KEY="$(sed -n 's/^Password (PublicKey): //p' <<< "$REALITY_KEYS")"
    else
        REALITY_KEYS="$(docker run --rm "$SINGBOX_IMAGE" generate reality-keypair)"
        REALITY_PRIVATE_KEY="$(sed -n 's/^PrivateKey: //p' <<< "$REALITY_KEYS")"
        REALITY_PUBLIC_KEY="$(sed -n 's/^PublicKey: //p' <<< "$REALITY_KEYS")"
    fi
    [[ -n "$REALITY_PRIVATE_KEY" && -n "$REALITY_PUBLIC_KEY" ]] \
        || { error "Could not generate a REALITY key pair"; false; }
    env_set REALITY_PRIVATE_KEY "$REALITY_PRIVATE_KEY" "$ENV_FILE"
    env_set REALITY_PUBLIC_KEY "$REALITY_PUBLIC_KEY" "$ENV_FILE"
    env_set REALITY_SHORT_ID "$(openssl rand -hex 8)" "$ENV_FILE"
fi

if [[ -z "$(env_get RATHOLE_PRIVATE_KEY "$ENV_FILE")" \
    || -z "$(env_get RATHOLE_PUBLIC_KEY "$ENV_FILE")" ]]; then
    RATHOLE_KEYS="$(docker run --rm "$RATHOLE_IMAGE" --genkey)"
    RATHOLE_PRIVATE_KEY="$(sed -n '/^Private Key:/{n;p;}' <<< "$RATHOLE_KEYS")"
    RATHOLE_PUBLIC_KEY="$(sed -n '/^Public Key:/{n;p;}' <<< "$RATHOLE_KEYS")"
    [[ -n "$RATHOLE_PRIVATE_KEY" && -n "$RATHOLE_PUBLIC_KEY" ]] \
        || { error "Could not generate a reverse transport key pair"; false; }
    env_set RATHOLE_PRIVATE_KEY "$RATHOLE_PRIVATE_KEY" "$ENV_FILE"
    env_set RATHOLE_PUBLIC_KEY "$RATHOLE_PUBLIC_KEY" "$ENV_FILE"
fi
env_set RATHOLE_CONTAINER_NAME \
    "$(env_get RATHOLE_CONTAINER_NAME "$ENV_FILE" feint-rathole)" "$ENV_FILE"
env_set RATHOLE_CONFIG_PATH \
    "$(env_get RATHOLE_CONFIG_PATH "$ENV_FILE" /opt/relay/rathole.toml)" "$ENV_FILE"
env_set RATHOLE_STATE_PATH \
    "$(env_get RATHOLE_STATE_PATH "$ENV_FILE" /opt/relay/state.json)" "$ENV_FILE"

if [[ -z "$(env_get REVERSE_PROXY_PORT "$ENV_FILE")" ]]; then
    reserved=(
        "$(env_get API_PORT "$ENV_FILE")"
        "$(env_get VLESS_PORT "$ENV_FILE")"
        "$(env_get VMESS_PORT "$ENV_FILE")"
        "$(env_get TROJAN_PORT "$ENV_FILE")"
        "$(env_get SHADOWSOCKS_PORT "$ENV_FILE")"
    )
    REVERSE_PROXY_PORT="$(port_find_free_unique tcp 20000 60000 "${reserved[@]}")"
    env_set REVERSE_PROXY_PORT "$REVERSE_PROXY_PORT" "$ENV_FILE"
fi
NODE_TEMPLATE="$(env_get NODE_TEMPLATE "$ENV_FILE" default)"
if [[ "$VPN_RUNTIME" == xray && "$NODE_TEMPLATE" != vless ]]; then
    error "Xray runtime requires the vless template"
    false
fi
REALITY_SERVER_NAME_DEFAULT=google.com
[[ "$NODE_TEMPLATE" != vless ]] || REALITY_SERVER_NAME_DEFAULT=vkvideo.ru
env_set REALITY_SERVER_NAME \
    "$(env_get REALITY_SERVER_NAME "$ENV_FILE" "$REALITY_SERVER_NAME_DEFAULT")" \
    "$ENV_FILE"

chmod 600 "$ENV_FILE"
chown 1000:1000 "$ENV_FILE"

COMPOSE_RELAY_VOL="$(basename "$INSTALL_DIR")_relay-data"
docker volume create "$COMPOSE_RELAY_VOL" >/dev/null 2>&1 || true
docker run --rm \
    -v "$COMPOSE_RELAY_VOL:/opt/relay" \
    alpine sh -c "mkdir -p /opt/relay && chown -R 1000:1000 /opt/relay"

"${COMPOSE[@]}" up -d --no-build --remove-orphans

info "Synchronizing the persisted sing-box config with the updated template"
sync_template

info "Waiting for node readiness"
wait_for_status

trap - ERR
rm -f "$ENV_BACKUP" "$CONFIG_BACKUP" "$RULESET_BACKUP"
success "Update complete ($(git rev-parse --short HEAD))"
