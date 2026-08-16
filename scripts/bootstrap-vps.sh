#!/usr/bin/env bash
# Ідемпотентний bootstrap чистого VPS (Debian/Ubuntu) під деплой olx-monitor.
# Детальний опис кожного кроку — docs/deploy.md, розділ «Bootstrap VPS з нуля».
#
# Що робить:
#   1. ставить Docker Engine + Compose plugin з офіційного репо Docker
#      (перевіряє версію Compose — оверлей вимагає >= 2.24 через теги !reset);
#   2. створює користувача для деплою й додає його в групу docker;
#   3. створює каталог бандла з правильними правами;
#   4. вмикає ufw і відкриває РІВНО 22 (SSH) — 80/443 сюди не входять, ними
#      керує спільний Traefik на рівні всього VPS, не цей скрипт;
#   5. вимикає apache2/nginx, якщо вони встановлені з образу VPS і конфліктують
#      із Traefik за 80/443. Traefik цей скрипт не чіпає — лише перевіряє й
#      друкує нагадування, якщо його немає.
#
# Кожен крок перевіряє поточний стан і пропускає себе, якщо вже виконаний —
# скрипт можна запускати повторно (напр. після невдалої спроби).
#
# НЕ робить: генерацію SSH-ключа для GitHub Actions, DNS, GitHub Secrets —
# це рішення людини (яке саме ім'я користувача завести в GitHub, який A-запис
# ставити), автоматизувати наосліп тут небезпечніше, ніж корисно. Дивись
# чек-лист у docs/deploy.md.
#
# Так само НЕ керує Traefik: спільний реверс-проксі на VPS (/root/traefik,
# network_mode: host) належить усьому серверу, а не тільки цьому сервісу, і
# цей скрипт не його власник. Максимум, що він робить, — перевіряє, що Traefik
# живий, і друкує нагадування зареєструвати роут (deploy/traefik/ad-monitor.yml,
# розділ «Реєстрація в Traefik» у docs/deploy.md).
#
# Запуск (від root або через sudo):
#   DEPLOY_USER=deploy DEPLOY_DIR=/opt/olx-monitor ./scripts/bootstrap-vps.sh

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Запусти від root або через sudo: sudo ./scripts/bootstrap-vps.sh" >&2
  exit 1
fi

if ! command -v apt-get >/dev/null 2>&1; then
  echo "Цей скрипт підтримує лише Debian/Ubuntu (потрібен apt-get)." >&2
  echo "На іншому дистрибутиві пройди кроки з docs/deploy.md руками." >&2
  exit 1
fi

DEPLOY_USER="${DEPLOY_USER:-deploy}"
DEPLOY_DIR="${DEPLOY_DIR:-/opt/olx-monitor}"
REQUIRED_COMPOSE_VERSION="2.24.0"

log() { printf '\n▸ %s\n' "$1"; }

# ─────────────────────────── 1. Docker + Compose ────────────────────────────
log "Docker Engine і Compose plugin"

compose_version_ok() {
  command -v docker >/dev/null 2>&1 || return 1
  local v
  v=$(docker compose version --short 2>/dev/null | sed 's/^v//') || return 1
  [ -n "$v" ] || return 1
  [ "$(printf '%s\n%s\n' "$REQUIRED_COMPOSE_VERSION" "$v" | sort -V | head -n1)" = "$REQUIRED_COMPOSE_VERSION" ]
}

if compose_version_ok; then
  echo "Docker $(docker version --format '{{.Server.Version}}'), Compose $(docker compose version --short) — уже стоїть, версія підходить."
else
  echo "Ставлю Docker з офіційного репо Docker (репо дистрибутива зазвичай тягне застарілий Compose plugin < 2.24)."
  apt-get update -y
  apt-get install -y ca-certificates curl gnupg

  install -m 0755 -d /etc/apt/keyrings
  if [ ! -f /etc/apt/keyrings/docker.asc ]; then
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
  fi

  . /etc/os-release
  # Debian і Ubuntu публікують окремі репозиторії Docker під тим самим форматом.
  docker_distro="ubuntu"
  [ "${ID:-}" = "debian" ] && docker_distro="debian"

  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${docker_distro} ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list

  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

  if ! compose_version_ok; then
    echo "Compose plugin усе одно < $REQUIRED_COMPOSE_VERSION після встановлення — онови docker-compose-plugin вручну." >&2
    exit 1
  fi
  echo "Встановлено: Docker $(docker version --format '{{.Server.Version}}'), Compose $(docker compose version --short)."
fi

systemctl enable --now docker >/dev/null 2>&1 || true

# ───────────────────────── 2. Користувач для деплою ─────────────────────────
log "Користувач '$DEPLOY_USER'"

if id "$DEPLOY_USER" >/dev/null 2>&1; then
  echo "Користувач $DEPLOY_USER уже існує."
else
  adduser --disabled-password --gecos "" "$DEPLOY_USER"
  echo "Створено користувача $DEPLOY_USER."
fi

if id -nG "$DEPLOY_USER" | grep -qw docker; then
  echo "$DEPLOY_USER уже в групі docker."
else
  usermod -aG docker "$DEPLOY_USER"
  echo "$DEPLOY_USER додано в групу docker (діє з наступного логіну/сесії SSH)."
fi

deploy_home=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)
if [ ! -d "$deploy_home/.ssh" ]; then
  install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$deploy_home/.ssh"
fi
if [ ! -f "$deploy_home/.ssh/authorized_keys" ]; then
  install -m 600 -o "$DEPLOY_USER" -g "$DEPLOY_USER" /dev/null "$deploy_home/.ssh/authorized_keys"
  echo "Створено порожній $deploy_home/.ssh/authorized_keys — додай туди публічний ключ Actions (docs/deploy.md)."
fi

# ──────────────────────────── 3. Каталог бандла ─────────────────────────────
log "Каталог бандла $DEPLOY_DIR"

if [ -d "$DEPLOY_DIR" ]; then
  echo "$DEPLOY_DIR уже існує."
else
  mkdir -p "$DEPLOY_DIR"
  echo "Створено $DEPLOY_DIR."
fi
chown "$DEPLOY_USER:$DEPLOY_USER" "$DEPLOY_DIR"
chmod 700 "$DEPLOY_DIR"

# ───────────────────────────── 4. Файрвол (ufw) ──────────────────────────────
log "Файрвол: 22, більше нічого від цього скрипта"

if ! command -v ufw >/dev/null 2>&1; then
  apt-get install -y ufw
fi

ufw allow 22/tcp comment "SSH" >/dev/null

# 80/443 (tcp) і 443/udp сюди навмисно не входять: ними керує спільний Traefik
# на рівні всього VPS (не цього сервісу), і вони вже мають бути відкриті як
# інваріант хоста — якщо ще ні, це поза межами bootstrap одного сервісу.

if ufw status | grep -q "Status: active"; then
  echo "ufw уже активний."
else
  ufw --force enable
  echo "ufw увімкнено."
fi
ufw status verbose

# ──────────────────────── 5. apache2/nginx проти Traefik ─────────────────────
log "Перевірка apache2/nginx — єдиних юнітів, які цей скрипт вимикає"

for svc in apache2 nginx; do
  if systemctl is-active --quiet "$svc" 2>/dev/null; then
    echo "Знайдено активний $svc — вимикаю, бо він конфліктує з Traefik за 80/443."
    systemctl disable --now "$svc"
  fi
done

# Це РІВНО ті два юніти вище, ніяких узагальнених "хтось слухає 80/443" —
# Traefik на цьому VPS ЗАКОННО тримає обидва порти, і скрипт не його власник:
# перевірка нижче тільки дивиться, чи він живий, і нагадує зареєструвати роут.
if systemctl is-active --quiet traefik 2>/dev/null || docker ps --format '{{.Names}}' 2>/dev/null | grep -qx traefik; then
  echo "Traefik активний і тримає 80/443 — це очікуваний стан, не конфлікт."
else
  echo "⚠️ Traefik не знайдено активним (ні як systemd-юніт, ні як контейнер 'traefik')." >&2
  echo "   Цей скрипт ним не керує — підніми/перевір його руками на VPS." >&2
fi

echo "Нагадування: роут цього сервісу (deploy/traefik/ad-monitor.yml) треба"
echo "скопіювати в /root/traefik/dynamic/ad-monitor.yml окремо — дивись"
echo "docs/deploy.md, розділ «Реєстрація в Traefik». Цей скрипт файл не чіпає."

log "Готово"
cat <<EOF
Далі (руками, дивись docs/deploy.md):
  1. Згенеруй SSH-ключ для GitHub Actions і додай публічну частину в
     $deploy_home/.ssh/authorized_keys.
  2. Заведи DNS A-запис домену на IP цього сервера — ДО першого деплою.
  3. Заповни GitHub Secrets (SSH_HOST, SSH_USER=$DEPLOY_USER, SSH_PRIVATE_KEY,
     SSH_KNOWN_HOSTS, PROD_ENV, GHCR_PULL_TOKEN).
  4. Зареєструй роут у Traefik: скопіюй deploy/traefik/ad-monitor.yml у
     /root/traefik/dynamic/ad-monitor.yml на сервері (hot-reload, без рестарту).
  5. Пуш у main — deploy.yml зробить решту.
EOF
