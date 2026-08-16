#!/usr/bin/env bash
# Ідемпотентний bootstrap чистого VPS (Debian/Ubuntu) під деплой olx-monitor.
# Детальний опис кожного кроку — docs/deploy.md, розділ «Bootstrap VPS з нуля».
#
# Що робить:
#   1. ставить Docker Engine + Compose plugin з офіційного репо Docker
#      (перевіряє версію Compose — оверлей вимагає >= 2.24.4 через тег
#      !override, див. коментар біля REQUIRED_COMPOSE_VERSION нижче);
#   2. створює користувача для деплою й додає його в групу docker;
#   3. створює каталог бандла з правильними правами;
#   4. файрвол: завжди дозволяє 22 (SSH), а 80/443 — рівно тоді, коли ufw
#      вмикає САМ ЦЕЙ СКРИПТ (інакше він же і відрізав би Traefik від світу);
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
# 2.24.4, а не 2.24.0: тег `!reset` справді з'явився у 2.24.0, але `!override`
# (яким docker-compose.prod.yml замінює `ports:` в api і web) — лише у 2.24.4.
# На 2.24.0–2.24.3 Compose не лається на невідомий тег, а МОВЧКИ зливає
# списки портів, і поряд із 127.0.0.1:8010/3030 лишається 0.0.0.0:8000/3000 з
# базового файла — тобто api і web світять у інтернет повз Traefik і повз TLS.
# Виміряно на бінарниках 2.24.0…2.24.6, див. docs/deploy.md, розділ 2.1.
REQUIRED_COMPOSE_VERSION="2.24.4"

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
  echo "Ставлю Docker з офіційного репо Docker (репо дистрибутива зазвичай тягне застарілий Compose plugin < 2.24.4)."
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
log "Файрвол: 22 завжди; 80/443 — лише якщо ufw вмикає цей скрипт"

if ! command -v ufw >/dev/null 2>&1; then
  apt-get install -y ufw
fi

ufw allow 22/tcp comment "SSH" >/dev/null

# Чи є ALLOW-правило на цей порт. `ufw status` друкує «80/tcp ALLOW Anywhere»,
# для IPv6 — «80/tcp (v6) ALLOW Anywhere (v6)», а правило, заведене без
# протоколу (`ufw allow 443`), — просто «443». Тому приймаємо обидві форми.
ufw_allows() {  # $1 — «80/tcp» / «443/tcp» / «443/udp»
  ufw status | awk -v p="$1" -v bare="${1%%/*}" '
    ($1 == p || $1 == bare) && ($2 == "ALLOW" || ($2 == "(v6)" && $3 == "ALLOW")) { found = 1 }
    END { exit !found }'
}

if ufw status | grep -q "Status: active"; then
  # ufw уже активний — його правила завів власник хоста, і 80/443 тут не наша
  # територія. Але мовчати не можна: якщо їх немає, Traefik недосяжний ззовні.
  echo "ufw уже активний — наявні правила не чіпаю."
  missing=""
  for p in 80/tcp 443/tcp 443/udp; do
    ufw_allows "$p" || missing="$missing $p"
  done
  if [ -n "$missing" ]; then
    echo "⚠️ У вже активному ufw НЕ відкриті:$missing" >&2
    echo "   Traefik (а з ним будь-який сайт на цьому VPS) ззовні недосяжний." >&2
    echo "   Відкрити:  ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp" >&2
  fi
else
  # ⚠️ НАЙДОРОЖЧЕ МІСЦЕ ЦЬОГО СКРИПТА. `ufw enable` ставить
  # DEFAULT_INPUT_POLICY=DROP — рівно в цю мить усе, чого немає в списку,
  # перестає бути доступним ззовні. Traefik піднятий із network_mode: host,
  # тобто слухає прямо в мережевому просторі хоста, і його трафік іде через
  # ланцюг INPUT, який ufw і фільтрує. (Звичне «ufw не бачить docker»
  # стосується лише published-портів bridge-мереж — вони йдуть через ланцюг
  # DOCKER і ufw справді обходять. Тут не той випадок.)
  #
  # Тому вмикати ufw з єдиним 22/tcp = покласти 80/443 і разом із ними ВСІ
  # сайти на цьому VPS, а не тільки цей сервіс, із максимально неочевидною
  # причиною. Відтворено на чистій Debian: лістенер на :80 віддавав 200 до
  # цього кроку і timeout після (docs/deploy.md, розділ 2.6).
  #
  # 80/443 належать Traefik і всьому хосту, а не цьому сервісу — але власником
  # НАСЛІДКУ стає той, хто натиснув `enable`. Тому вмикаємо разом із ними.
  ufw allow 80/tcp  comment "Traefik: інваріант VPS, не цього сервісу" >/dev/null
  ufw allow 443/tcp comment "Traefik: інваріант VPS, не цього сервісу" >/dev/null
  ufw allow 443/udp comment "Traefik HTTP/3: інваріант VPS" >/dev/null
  ufw --force enable
  echo "ufw увімкнено: 22/tcp (SSH) + 80/443 tcp і 443/udp для Traefik."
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
#
# Ім'я контейнера залежить від того, ЯК Traefik піднятий: `container_name:
# traefik` дає рівно `traefik`, а звичайний `docker compose up` у /root/traefik
# — `traefik-traefik-1` (проєкт-сервіс-індекс), Compose v1 — `traefik_traefik_1`.
# Колишній `grep -qx traefik` бачив лише перший варіант, тому на живому сервері,
# де Traefik піднятий через compose, друкував хибну тривогу з порадою піднімати
# його руками. Регулярка нижче приймає всі три форми й не чіпляє сусідів
# на кшталт `traefik-certs-dumper`.
if systemctl is-active --quiet traefik 2>/dev/null \
  || docker ps --format '{{.Names}}' 2>/dev/null | grep -qE '(^|[-_])traefik([-_][0-9]+)?$'; then
  echo "Traefik активний і тримає 80/443 — це очікуваний стан, не конфлікт."
else
  echo "⚠️ Traefik не знайдено активним (ні як systemd-юніт, ні як контейнер traefik*)." >&2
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
