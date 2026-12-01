#!/usr/bin/env bash
# Kelepir Radar - Linux sunucu kurulumu (Docker Compose, sunucu modu). Surum 1.1.
#
#   bash deploy/install/linux/kur.sh [--data KLASOR] [--port 8765] [--yes]
#
# Adimlar (hepsi tekrar calistirilabilir; ikinci calistirma = guncelleme):
#   1. docker ve "docker compose" eklentisini kontrol eder;
#   2. veri klasorunu sorar (varsayilan /opt/kelepir-veri ya da <uygulama>/kelepir-veri) ve olusturur;
#   3. panel parolasini sorar (en az 16 karakter) ya da uretir; YALNIZCA <veri>/secrets.yaml'a yazar
#      (dosya yoksa ya da kullanilabilir panel_password yoksa; diger anahtarlara dokunmaz; chmod 600);
#   4. compose icin deploy/install/linux/.env yazar (veri klasoru, port, UID/GID; parola yok);
#   5. docker compose ... up -d --build;
#   6. LAN adresini yazar: http://<LAN IP>:8765/kurulum (ilk kurulum sihirbazi).
#
# Uygulama sahibinden.com / arabam.com'a hicbir istek gondermez; ilanlar kullanicinin kendi
# tarayicisindan (Gozcu eklentisi) gelir. Bu betik yalnizca Docker imajini derler.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"
ENV_FILE="$SCRIPT_DIR/.env"
MIN_PW_LEN=16

DATA_DIR=""
PORT=""
ASSUME_YES=0

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf '    UYARI: %s\n' "$*" >&2; }
die()  { printf '\nHATA: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
Kullanim: bash deploy/install/linux/kur.sh [secenekler]
  --data KLASOR   veri klasoru (varsayilan: /opt/kelepir-veri ya da <uygulama>/kelepir-veri)
  --port PORT     panel portu (varsayilan 8765)
  --yes, -y       soru sorma: varsayilanlari kullan, parolayi uret
  --help, -h      bu yardim
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --data) [ "$#" -ge 2 ] || die "--data bir klasor ister"; DATA_DIR="$2"; shift 2 ;;
        --port) [ "$#" -ge 2 ] || die "--port bir sayi ister"; PORT="$2"; shift 2 ;;
        --yes|-y) ASSUME_YES=1; shift ;;
        --help|-h) usage; exit 0 ;;
        *) usage; die "Bilinmeyen secenek: $1" ;;
    esac
done

ask() {
    # ask "Soru" "varsayilan" -> answer on stdout (the default with --yes or without a terminal)
    local question="$1" default="$2" answer=""
    if [ "$ASSUME_YES" -eq 1 ] || [ ! -t 0 ]; then
        printf '%s\n' "$default"
        return
    fi
    read -r -p "$question [$default]: " answer || true
    printf '%s\n' "${answer:-$default}"
}

env_value() {
    # env_value FILE KEY -> value of KEY=VALUE in FILE (empty when missing)
    [ -f "$1" ] || return 0
    sed -n "s/^$2=//p" "$1" | tail -n 1
}

say "Kelepir Radar sunucu kurulumu basliyor ($APP_DIR)"
[ -f "$APP_DIR/requirements.txt" ] && [ -d "$APP_DIR/src/kelepir" ] \
    || die "$APP_DIR bir Kelepir Radar klasoru degil (requirements.txt ve src/kelepir yok)."

# 1. Docker ----------------------------------------------------------------------------------------
step "Docker kontrolu"
command -v docker >/dev/null 2>&1 \
    || die "docker bulunamadi. Kurulum: https://docs.docker.com/engine/install/ (Debian/Ubuntu: 'docker-ce' + 'docker-compose-plugin')."
docker compose version >/dev/null 2>&1 \
    || die "'docker compose' eklentisi yok. Debian/Ubuntu: sudo apt install docker-compose-plugin"
if ! docker info >/dev/null 2>&1; then
    die "Docker'a erisilemiyor. Betigi sudo ile calistirin ya da kullaniciyi 'docker' grubuna ekleyin: sudo usermod -aG docker \$USER (sonra oturumu kapatip acin)."
fi
say "    $(docker compose version | head -n 1)"

# 2. Data folder -----------------------------------------------------------------------------------
step "Veri klasoru"
if [ -z "$DATA_DIR" ]; then
    previous="$(env_value "$ENV_FILE" KELEPIR_DATA_HOST)"
    if [ -n "$previous" ]; then
        default_dir="$previous"
    elif [ "$(id -u)" -eq 0 ] || [ -w /opt ]; then
        default_dir="/opt/kelepir-veri"
    else
        default_dir="$APP_DIR/kelepir-veri"
    fi
    say "    Veritabani, ayarlar ve secrets.yaml burada durur (en az 2 GB, onerilen 5 GB bos alan)."
    DATA_DIR="$(ask "    Veri klasoru" "$default_dir")"
fi
case "$DATA_DIR" in
    /*) ;;
    *) DATA_DIR="$PWD/$DATA_DIR" ;;
esac
mkdir -p "$DATA_DIR" || die "Klasor olusturulamadi: $DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"
say "    $DATA_DIR"

free_kb="$(df -Pk "$DATA_DIR" | awk 'NR==2 {print $4}')"
if [ -n "$free_kb" ] && [ "$free_kb" -lt 2097152 ]; then
    warn "Bu diskte 2 GB'tan az bos alan var ($((free_kb / 1024)) MB). Onerilen en az 5 GB."
fi

# Container user = owner of the data folder (never root inside the container).
owner_user="${SUDO_USER:-$(id -un)}"
KELEPIR_UID="$(id -u "$owner_user")"
KELEPIR_GID="$(id -g "$owner_user")"
if [ "$KELEPIR_UID" -eq 0 ]; then
    KELEPIR_UID=1000
    KELEPIR_GID=1000
fi
if [ "$(id -u)" -eq 0 ]; then
    chown "$KELEPIR_UID:$KELEPIR_GID" "$DATA_DIR"
fi
chmod 700 "$DATA_DIR" || warn "chmod 700 $DATA_DIR yapilamadi."

# 3. Panel password (only into secrets.yaml) -------------------------------------------------------
step "Panel parolasi"
SECRETS_FILE="$DATA_DIR/secrets.yaml"
SECRETS_TMP="$DATA_DIR/.secrets.yaml.tmp"

current_password_length() {
    # Length of the existing panel_password value (0 when missing or empty). Never prints the value.
    [ -f "$SECRETS_FILE" ] || { printf '0\n'; return; }
    local value
    value="$(sed -n 's/^panel_password:[[:space:]]*//p' "$SECRETS_FILE" | tail -n 1)"
    value="${value%%[[:space:]]#*}"
    value="${value%"${value##*[![:space:]]}"}"
    value="${value#\"}"; value="${value%\"}"
    value="${value#\'}"; value="${value%\'}"
    printf '%s\n' "${#value}"
}

generate_password() {
    # Runs in a $(...) subshell: "head -c" closes the pipe early (SIGPIPE), so pipefail is off here.
    set +o pipefail
    if command -v python3 >/dev/null 2>&1; then
        python3 -c 'import secrets; print(secrets.token_urlsafe(18))'
    elif command -v openssl >/dev/null 2>&1; then
        openssl rand -base64 30 | tr -dc 'A-Za-z0-9' | head -c 24; printf '\n'
    else
        LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24; printf '\n'
    fi
}

existing_len="$(current_password_length)"
if [ "$existing_len" -ge "$MIN_PW_LEN" ]; then
    say "    secrets.yaml icinde panel parolasi zaten var; korunuyor."
else
    if [ "$existing_len" -gt 0 ]; then
        warn "Mevcut panel_password $MIN_PW_LEN karakterden kisa; uygulama onunla baslamaz. Yenisi belirlenecek."
    fi
    PW=""
    GENERATED=0
    if [ "$ASSUME_YES" -eq 1 ] || [ ! -t 0 ]; then
        GENERATED=1
    else
        say "    Panel yerel agdan acilacagi icin parola zorunlu (en az $MIN_PW_LEN karakter)."
        say "    Bos birakip Enter'a basarsaniz guclu bir parola uretilir."
        for _ in 1 2 3; do
            read -r -s -p "    Parola: " PW || true; printf '\n'
            if [ -z "$PW" ]; then GENERATED=1; break; fi
            if [ "${#PW}" -lt "$MIN_PW_LEN" ]; then
                warn "Parola en az $MIN_PW_LEN karakter olmali (${#PW} girildi)."; PW=""; continue
            fi
            read -r -s -p "    Parola (tekrar): " PW2 || true; printf '\n'
            if [ "$PW" != "$PW2" ]; then
                warn "Parolalar ayni degil."; PW=""; continue
            fi
            break
        done
        unset PW2
        [ "$GENERATED" -eq 1 ] || [ -n "$PW" ] || die "Gecerli bir parola girilmedi."
    fi
    if [ "$GENERATED" -eq 1 ]; then
        PW="$(generate_password)"
        [ "${#PW}" -ge "$MIN_PW_LEN" ] || die "Parola uretilemedi."
    fi
    # YAML double-quoted value: escape backslash and double quote.
    PW_YAML="${PW//\\/\\\\}"
    PW_YAML="${PW_YAML//\"/\\\"}"
    umask 077
    if [ -f "$SECRETS_FILE" ]; then
        # Keep every other key and comment; replace only an empty/short panel_password line.
        grep -v '^panel_password:' "$SECRETS_FILE" > "$SECRETS_TMP" || true
        if [ -s "$SECRETS_TMP" ] && [ -n "$(tail -c 1 "$SECRETS_TMP")" ]; then printf '\n' >> "$SECRETS_TMP"; fi
        printf 'panel_password: "%s"\n' "$PW_YAML" >> "$SECRETS_TMP"
        mv -f "$SECRETS_TMP" "$SECRETS_FILE"
    else
        printf '# Kelepir Radar gizli ayarlari (kur.sh). Bu dosyayi kimseyle paylasmayin.\npanel_password: "%s"\n' "$PW_YAML" > "$SECRETS_FILE"
    fi
    chmod 600 "$SECRETS_FILE"
    if [ "$(id -u)" -eq 0 ]; then chown "$KELEPIR_UID:$KELEPIR_GID" "$SECRETS_FILE"; fi
    say "    Parola $SECRETS_FILE dosyasina yazildi (chmod 600)."
    if [ "$GENERATED" -eq 1 ]; then
        say ""
        say "    *** Uretilen panel parolasi (yalnizca simdi gosteriliyor, bir yere not edin): ***"
        say "        $PW"
        say ""
    fi
    unset PW PW_YAML
fi

# 4. Compose .env (no secrets) ---------------------------------------------------------------------
step "Compose ayarlari"
if [ -z "$PORT" ]; then
    previous_port="$(env_value "$ENV_FILE" KELEPIR_PORT)"
    PORT="${previous_port:-8765}"
fi
case "$PORT" in
    ''|*[!0-9]*) die "Gecersiz port: $PORT" ;;
esac
cat > "$ENV_FILE" <<EOF
# Kelepir Radar compose ayarlari (kur.sh yazdi; parola burada DEGIL, veri klasorundeki secrets.yaml'da).
KELEPIR_DATA_HOST=$DATA_DIR
KELEPIR_PORT=$PORT
KELEPIR_UID=$KELEPIR_UID
KELEPIR_GID=$KELEPIR_GID
EOF
say "    $ENV_FILE"

# 5. Build + start ---------------------------------------------------------------------------------
step "Imaj derleniyor ve baslatiliyor (ilk seferde birkac dakika)"
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d --build

# 6. Wait for the panel ----------------------------------------------------------------------------
step "Panel bekleniyor"
up=0
for _ in $(seq 1 45); do
    code="000"
    if command -v curl >/dev/null 2>&1; then
        code="$(curl -s -o /dev/null -m 3 -w '%{http_code}' "http://127.0.0.1:$PORT/saglik" || true)"
    elif command -v wget >/dev/null 2>&1; then
        if wget -q -T 3 -O /dev/null "http://127.0.0.1:$PORT/saglik" 2>/dev/null; then code="200"; fi
    fi
    # Any HTTP answer (200, or 401/403 because the panel password is on) means the app is up.
    if [ -n "$code" ] && [ "$code" != "000" ]; then up=1; break; fi
    sleep 2
done

lan_ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
if [ -z "$lan_ip" ]; then
    lan_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<NF;i++) if ($i=="src") print $(i+1)}' | head -n 1 || true)"
fi
lan_ip="${lan_ip:-SUNUCU-IP}"

if [ "$up" -eq 1 ]; then
    say ""
    say "Kelepir Radar calisiyor."
    say "  Kurulum sihirbazi:  http://$lan_ip:$PORT/kurulum"
    say "  Panel:              http://$lan_ip:$PORT/"
    say "  Giris: panel parolasi (secrets.yaml -> panel_password)."
    say "  Gozcu eklentisinde 'Uygulama adresi': http://$lan_ip:$PORT"
    say ""
    say "Guncellemek icin bu betigi tekrar calistirin. Kayitlar:"
    say "  docker compose --env-file $ENV_FILE -f $COMPOSE_FILE logs -f"
    say "Guvenlik duvari kullaniyorsaniz yalnizca yerel aga acin (ornek: sudo ufw allow from 192.168.0.0/16 to any port $PORT proto tcp)."
else
    warn "Panel 90 sn icinde cevap vermedi. Son kayitlar:"
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" logs --tail 40 kelepir || true
    die "Uygulama baslamadi. 'panel_password' hatasi varsa $SECRETS_FILE dosyasini kontrol edin ve betigi tekrar calistirin."
fi
