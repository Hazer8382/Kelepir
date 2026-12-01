#!/usr/bin/env bash
# Kelepir - Linux tek komutla kurulum / guncelleme (GitHub Releases).
#
#   curl -fsSLO https://github.com/Hazer8382/Kelepir/releases/latest/download/kelepir-kur.sh
#   sudo bash kelepir-kur.sh            # secenekler kur.sh'a gecer: --data KLASOR --port 8765 --yes
#
# Ne yapar:
#   1. son surumun kaynak paketini (Kelepir-linux.tar.gz) GitHub Releases'ten indirir;
#   2. /opt/kelepir-radar klasorune acar (varsa gunceller; deploy/install/linux/.env korunur);
#   3. Docker yoksa kurmayi onerir (get.docker.com);
#   4. deploy/install/linux/kur.sh'i calistirir (veri klasoru, panel parolasi, docker compose).
# Veri klasorune (varsayilan /opt/kelepir-veri) hic dokunmaz.
set -euo pipefail

REPO="${KELEPIR_REPO:-Hazer8382/Kelepir}"
TAG="${KELEPIR_VERSION:-latest}"
APP_DIR="${KELEPIR_APP_DIR:-/opt/kelepir-radar}"
ASSET="Kelepir-linux.tar.gz"

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
die()  { printf '\nHATA: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "root olarak calistir: sudo bash $0 $*"
command -v curl >/dev/null 2>&1 || die "curl gerekli (Debian/Ubuntu: apt install curl)"
command -v tar  >/dev/null 2>&1 || die "tar gerekli"

if [ "$TAG" = "latest" ]; then
    URL="https://github.com/$REPO/releases/latest/download/$ASSET"
else
    URL="https://github.com/$REPO/releases/download/$TAG/$ASSET"
fi

step "Docker kontrolu"
if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    say "    Docker (ve compose eklentisi) bulunamadi."
    answer="h"
    if [ -t 0 ]; then
        read -r -p "    Docker'i resmi betikle (get.docker.com) simdi kurayim mi? [E/h] " answer || true
        answer="${answer:-e}"
    fi
    case "$answer" in
        e|E|evet|y|Y) curl -fsSL https://get.docker.com | sh ;;
        *) die "Docker'i kurup tekrar calistir: https://docs.docker.com/engine/install/" ;;
    esac
fi

step "Indiriliyor: $URL"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fL --retry 3 -o "$TMP/$ASSET" "$URL" || die "indirilemedi: $URL"
mkdir -p "$TMP/src"
tar -xzf "$TMP/$ASSET" -C "$TMP/src"
SRC="$(find "$TMP/src" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
[ -f "$SRC/deploy/install/linux/kur.sh" ] || die "paket beklenen dosyalari icermiyor"

step "Uygulama klasoru: $APP_DIR"
if [ -f "$APP_DIR/deploy/install/linux/.env" ]; then
    cp "$APP_DIR/deploy/install/linux/.env" "$TMP/env.keep"
fi
if [ -d "$APP_DIR" ]; then
    say "    var olan kurulum guncelleniyor"
    rm -rf "$APP_DIR.eski"
    mv "$APP_DIR" "$APP_DIR.eski"
fi
mv "$SRC" "$APP_DIR"
if [ -f "$TMP/env.keep" ]; then
    cp "$TMP/env.keep" "$APP_DIR/deploy/install/linux/.env"
fi
rm -rf "$APP_DIR.eski"

step "Kurulum betigi"
exec bash "$APP_DIR/deploy/install/linux/kur.sh" "$@"
