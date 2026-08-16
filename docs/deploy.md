# Деплой: bootstrap VPS з нуля і GitHub Secrets

Для кого цей документ: власник проекту сідає за чистий VPS (жодного пакета,
крім базової ОС) і хоче дійти до працюючого автодеплою в `main`, не вгадуючи
нічого. Усе нижче звірено з реальним вмістом
[`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) і
[`.github/workflows/ci.yml`](../.github/workflows/ci.yml) — якщо колись
розійдеться з файлами, вір файлам, а не цьому тексту, і онови документ.

## 1. Як це працює

```
push у main
  → CI (lint-api, test-api, web, compose-config) — гейт, той самий workflow, що й на PR
  → build: api і web паралельно → GHCR, тег = SHA коміту
  → deploy: SSH на VPS
      → зібрати бандл із 4 файлів і залити на сервер
      → docker login ghcr.io (окремий токен, тільки на час деплою)
      → make prod-pull → make prod-migrate → make prod-up → make prod-health
      → перевірка celery: worker і beat running і не в циклі рестартів
      → зовнішня перевірка https://$DOMAIN/ (TLS і маршрутизацію робить спільний
        Traefik на хості, поза цим бандлом)
```

**Що означає зелений деплой.** Рівно чотири твердження: міграції застосовані,
`api` віддає `/health`, `web` рендериться через внутрішню мережу, і `worker`
із `beat` живі (running і без нових рестартів за вікно спостереження). Останнє
перевіряється окремо від `make prod-health` навмисно: `prod-health` дивиться
лише на api і web, тобто на те, що видно ззовні, — а мертвий celery ззовні не
видно ніяк, сайт відкривається як завжди, просто фільтри перестають
опитуватися.

Чого зелений деплой **не** гарантує: що працює Telegram-бот (без
`TELEGRAM_BOT_TOKEN` він штатно виходить з кодом 0, і деплой це не червонить —
див. розділ 4.1), що воркер справді достукався до OLX, і що сертифікат
випустив саме Let's Encrypt, а не локальний CA (це перевіряється очима, розділ
4.2). Сертифікат і TLS тепер узагалі поза бандлом деплою — їх видає спільний
Traefik на хості, який деплой не рестартує й не чіпає.

Ключова річ, яка не очевидна з коду й пояснює половину решти документа:
**VPS нічого не збирає і не має вихідників.** Там немає ні `apps/`, ні
`docker/Dockerfile.*`, ні клону репозиторію. Образи `api` і `web` збирає
GitHub Actions і кладе в GHCR під тегом SHA коміту; сервер робить рівно
`docker pull` готового образу. Причина проста: збірка Next.js їсть 1–2 ГБ
RAM, а дешевий VPS цього не витягне.

Що фізично приїжджає на сервер при кожному деплої (крок «Зібрати бандл» у
`deploy.yml`) — рівно чотири файли, перезаписуючи попередню версію:

- `docker-compose.yml`
- `docker-compose.prod.yml`
- `Makefile`
- `.env` — зібраний із секрету `PROD_ENV` на льоту, ніколи не лежить у git

Реверс-проксі в цьому бандлі немає: єдина точка входу на VPS — спільний
Traefik v3 (`/root/traefik`, `network_mode: host`), який належить усьому
серверу, а не цьому сервісу, і живе поза деплоєм. Його роут під версійним
контролем окремо — `deploy/traefik/ad-monitor.yml` (розділ «Реєстрація в
Traefik» нижче).

Деплой одразу після push — не паралельний і не миттєвий: `concurrency`-група
`deploy-production` в `deploy.yml` не дає двом деплоям бігти одночасно (щоб
не піти двома `alembic upgrade head` по одній базі), і новий запуск чекає в
черзі, а не обриває попередній.

## 2. Bootstrap VPS з нуля

Розраховано на чистий Debian/Ubuntu VPS. Кроки нижче можна пройти руками
командами з цього розділу, або одним прогоном
[`scripts/bootstrap-vps.sh`](../scripts/bootstrap-vps.sh) (ідемпотентний,
покриває пункти 2.1–2.4 і 2.6 — файрвол, але рівно `22/tcp`, і перевірку
apache2/nginx проти Traefik із 2.5, без керування самим Traefik). Скрипт
свідомо **не** займається генерацією SSH-ключа для Actions, DNS, GitHub
Secrets і реєстрацією роуту в Traefik (2.3, 2.7, 2.8) — це рішення людини:
яке саме ім'я користувача завести, який ключ де зберегти. Псевдо-автоматика
цих кроків небезпечніша за чесний чек-лист, який тут і є.

```bash
sudo DEPLOY_USER=deploy DEPLOY_DIR=/opt/olx-monitor ./scripts/bootstrap-vps.sh
```

### 2.1. Docker і плагін Compose

> ⚠️ **Потрібен Docker Compose ≥ 2.24.** `docker-compose.prod.yml` використовує
> YAML-теги `!reset` (щоб буквально зняти `build:` і `ports:` з базового
> файла), і їх підтримали лише в Compose 2.24 (січень 2024). На старішій
> версії файл **не прочитається взагалі** — і помилка виглядатиме як загадкове
> падіння парсера, а не як «онови Compose». Саме тому крок «Перевірити
> оточення VPS» у `deploy.yml` звіряє версію словами ще до першого деплою.

Перевірити поточну версію:

```bash
docker compose version --short
```

Якщо `docker` узагалі немає, або версія Compose нижча за `2.24.0` — типова
пастка тут репозиторій дистрибутива (`apt install docker-compose-plugin` з
Ubuntu/Debian репо тягне застарілу збірку). Онови з офіційного репо Docker:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo tee /etc/apt/keyrings/docker.asc >/dev/null
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

docker compose version --short   # має бути >= 2.24.0
```

(Для Debian заміни `ubuntu` на `debian` в обох URL.)

### 2.2. Користувач для деплою

Actions заходить по SSH не під root:

```bash
sudo adduser --disabled-password --gecos "" deploy
sudo usermod -aG docker deploy   # без цього docker-команди впадуть на "permission denied"
```

Членство в групі `docker` діє з наступного логіну — якщо перевіряєш у тій же
сесії, `newgrp docker` або новий SSH-конект.

### 2.3. SSH-ключ для GitHub Actions

Генерується окремо від будь-якого особистого ключа — цей ключ живе лише в
GitHub Secrets і бачить лише деплой-каталог:

```bash
ssh-keygen -t ed25519 -C "github-actions-deploy" -f ./deploy_key -N ""
```

- Публічна частина (`deploy_key.pub`) → на сервер, у
  `/home/deploy/.ssh/authorized_keys`:

  ```bash
  sudo mkdir -p /home/deploy/.ssh
  cat deploy_key.pub | sudo tee -a /home/deploy/.ssh/authorized_keys
  sudo chown -R deploy:deploy /home/deploy/.ssh
  sudo chmod 700 /home/deploy/.ssh
  sudo chmod 600 /home/deploy/.ssh/authorized_keys
  ```

- Приватна частина (`deploy_key`, без пароля — `deploy.yml` заходить у
  неінтерактивному `BatchMode`) → секрет `SSH_PRIVATE_KEY` (розділ 3).
  Видали локальну копію після того, як секрет збережено.
- Відбиток хоста для `SSH_KNOWN_HOSTS` (окремо, не з локальної машини —
  щоб не тягнути в секрет чужі записи з власного `~/.ssh/known_hosts`):

  ```bash
  ssh-keyscan -H <IP_або_домен_сервера> > known_hosts_deploy
  cat known_hosts_deploy   # це і йде в секрет SSH_KNOWN_HOSTS
  ```

`deploy.yml` навмисно піднімає `StrictHostKeyChecking=yes` зі своїм
`known_hosts` — приймати будь-який ключ (`=no`) означало б довірити
приватний ключ і `PROD_ENV` першому, хто перехопить маршрут.

### 2.4. Каталог бандла

```bash
sudo mkdir -p /opt/olx-monitor
sudo chown deploy:deploy /opt/olx-monitor
sudo chmod 700 /opt/olx-monitor
```

Шлях — довільний, головне узгодити з репозиторним значенням `DEPLOY_DIR`
(Settings → Secrets and variables → Actions → **Variables**, не Secrets;
`deploy.yml` бере його як `vars.DEPLOY_DIR`, дефолт — `olx-monitor` відносно
домівки `deploy`). Якщо задаєш variable — постав туди саме такий шлях, як
створив тут.

### 2.5. Порти 80 і 443 мають бути зайняті Traefik

Це вже не одноразова перевірка перед першим деплоєм цього сервісу, а
**постійний інваріант усього VPS**, і власник цього інваріанта — спільний
Traefik v3 (`/root/traefik`, `network_mode: host`), не olx-monitor. Правильний
стан тепер зворотний до інтуїтивного: **80 і 443 мають бути зайняті
Traefik'ом**. Вільні 80/443 на цьому сервері означають не «готово до деплою»,
а «Traefik не піднявся» — і саме так це варто читати.

Перевірити, хто слухає:

```bash
sudo ss -ltnp | grep -E ':80|:443'
```

Очікується, що обидва порти тримає процес Traefik (контейнер `traefik` у
`network_mode: host`). Якщо натомість там `apache2` чи `nginx` —
передвстановлений з образу VPS веб-сервер конфліктує з Traefik, і його треба
вимкнути:

```bash
sudo systemctl disable --now apache2   # або nginx
```

`scripts/bootstrap-vps.sh` робить рівно це — вимикає лише `apache2`/`nginx`,
якщо вони активні, і ніяк не керує самим Traefik (не його власник). Якщо ні
`apache2`/`nginx`, ні Traefik не слухають 80/443 — Traefik на цьому VPS ще не
піднятий, і це виходить за межі bootstrap одного сервісу: підіймати чи
перевіряти спільний Traefik — окрема дія на рівні VPS, не тут.

### 2.6. Файрвол: 22 від цього скрипта, 80/443 — інваріант VPS

```bash
sudo apt-get install -y ufw
sudo ufw allow 22/tcp
sudo ufw enable
sudo ufw status verbose
```

`scripts/bootstrap-vps.sh` відкриває рівно `22/tcp`. **80/443 (tcp) і 443/udp
у цей список навмисно не входять** — вони вже мають бути відкриті глобально
на рівні всього VPS під Traefik, який обслуговує (потенційно) не лише цей
сервіс. Це не крок bootstrap конкретного сервісу, а окремий інваріант хоста.

**8010 (api) і 3030 (web) відкривати не треба і не можна** — і це не
недогляд, а весь сенс контуру. `docker-compose.prod.yml` публікує їх лише на
loopback (`127.0.0.1:8010`, `127.0.0.1:3030`), а `compose-config` у `ci.yml`
на кожному PR рендерить фінальний конфіг і падає, якщо хоч один біндинг не
`127.0.0.1`. Відкритий 8010/3030 у файрволі поверх loopback-публікації в
Compose нічого не додає, окрім зайвої поверхні атаки, якщо хтось випадково
зніме `!override` в майбутньому PR.

### 2.7. DNS — до першого деплою

A-запис домену повинен вказувати на IP сервера **раніше**, ніж запуститься
перший деплой:

```bash
dig +short A your-domain.example.com
```

Traefik випускає сертифікат Let's Encrypt через резолвер `le` (HTTP-01
challenge на порту 80) при першому запиті до роуту `ad-monitor`. Якщо DNS ще
не резолвиться на цей сервер, ACME-запит провалиться, і крок «Зовнішня
перевірка https» у `deploy.yml` почервоніє (хоч сам стек olx-monitor буде
піднятий).

### 2.8. Реєстрація в Traefik

`scripts/bootstrap-vps.sh` цей крок не робить — він не власник Traefik
(розділ 2.5). Роут для домену цього сервісу під версійним контролем у репо:
[`deploy/traefik/ad-monitor.yml`](../deploy/traefik/ad-monitor.yml).

Скопіювати на сервер:

```bash
scp deploy/traefik/ad-monitor.yml root@your-domain.example.com:/root/traefik/dynamic/ad-monitor.yml
```

Traefik читає `/root/traefik/dynamic/*.yml` file-провайдером із `watch` і
підхоплює зміну сам, за секунду-дві. **Рестарт контейнера Traefik не
потрібен.**

Файл `/root/traefik/dynamic/ad-monitor.yml` на сервері вже може існувати в
мінімальній формі — голий роут без middleware'ів. Версія з репо його
повністю замінює, додаючи стиснення відповідей і security-заголовки
(HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
прибраний `Server`), які раніше давав Caddy, а тепер бере на себе Traefik.

> ⚠️ **`entryPoints` і `certResolver` у цьому файлі мусять збігатися зі
> static-конфігом Traefik** (`/root/traefik/traefik.yml`) — поточні значення
> `websecure` і `le`. При розбіжності Traefik **не падає й не пише помилку в
> лог** — він мовчки ігнорує весь роутер, і єдиний видимий симптом буде
> «404 від Traefik на домені» (Traefik технічно живий, TLS termination
> працює, просто немає роутера, який відповідає на `Host(...)`). Якщо колись
> static-конфіг Traefik зміниться (інший entryPoint чи інший
> certResolver) — цей файл треба оновити разом із ним, інакше роут мовчки
> зникне після наступного копіювання.

## 3. GitHub Secrets

Settings → Secrets and variables → Actions → **Secrets**. Імена — рівно ті,
що читає `deploy.yml` (перевірено грепом, див. розділ «Перевірка» нижче).

| Секрет | Що всередині | Де взяти | Що зламається без нього |
| --- | --- | --- | --- |
| `SSH_HOST` | IP або домен VPS | від хостера / DNS | SSH не підключиться, деплой падає на кроці «Налаштувати SSH» |
| `SSH_USER` | ім'я користувача деплою, напр. `deploy` | сам створив у 2.2 | те саме |
| `SSH_PORT` | порт SSH (необов'язковий секрет, дефолт `22`) | стандартний або свій, якщо змінював | деплой підключиться не на той порт |
| `SSH_PRIVATE_KEY` | приватний ключ **без пароля**, весь файл разом із `-----BEGIN...-----`/`-----END...-----` | згенерував у 2.3 | `Permission denied (publickey)` |
| `SSH_KNOWN_HOSTS` | вивід `ssh-keyscan -H` для сервера | 2.3 | `Host key verification failed` |
| `PROD_ENV` | **весь файл `.env`** одним блоком (не одне значення!) | зібрати з `.env.example`, див. нижче | без нього крок «Зібрати бандл» падає одразу з поясненням |
| `GHCR_PULL_TOKEN` | GitHub PAT (classic або fine-grained) зі скоупом **`read:packages`** | GitHub → Settings → Developer settings → Personal access tokens | сервер не залогіниться в GHCR, `make prod-pull` дістане 401/403 |

`SSH_PORT` не входить у перевірку «шість секретів на місці» в `deploy.yml`
(там саме шість: `SSH_HOST`, `SSH_USER`, `SSH_PRIVATE_KEY`,
`SSH_KNOWN_HOSTS`, `PROD_ENV`, `GHCR_PULL_TOKEN`) — тому що в нього є дефолт
`22` прямо в workflow, і відсутність секрету — штатний випадок, а не помилка.

Окремо репозиторна **змінна** (Variables, не Secrets) — `DEPLOY_DIR`, каталог
бандла на сервері; дефолт `olx-monitor`.

`GITHUB_TOKEN` у `build`-джобі — вбудований токен раннера, GitHub видає його
сам на кожен прогін. Заводити нічого не треба, він не з'являється в списку
Secrets.

### 3.1. `PROD_ENV` — найнезвичніша частина схеми

Це не «один секрет — одне значення», а **весь вміст файла `.env`**,
вставлений у поле секрету одним блоком, рядок за рядком, як є.

**Як зібрати.** Візьми [`.env.example`](../.env.example) за основу — там
кожна змінна вже з коментарем навіщо вона. Мінімальний робочий приклад для
прода (плейсхолдери, не справжні значення):

```bash
COMPOSE_PROJECT_NAME=olx-monitor
ENVIRONMENT=prod
LOG_LEVEL=INFO

DOMAIN=ad-monitor.spread-monitor.xyz

POSTGRES_USER=olx
POSTGRES_PASSWORD=<openssl rand -hex 24>
POSTGRES_DB=olx_monitor

REDIS_DB=0

CORS_ORIGINS=https://olx-monitor.example.com

FILTER_SCHEDULER_INTERVAL_SECONDS=10
OLX_MAX_PAGES_PER_POLL=3
OLX_MAX_CONCURRENT_REQUESTS=2
LISTING_MAX_AGE_DAYS=3

LISTING_TRACKER_INTERVAL_SECONDS=300
LISTING_TRACKER_BATCH_SIZE=25

PHOTO_HASH_INTERVAL_SECONDS=60
PHOTO_HASH_BATCH_SIZE=200
PHOTO_MIN_REQUEST_INTERVAL_SECONDS=0.25
PHOTO_HASH_CONCURRENCY=4

DEDUP_PHASH_MAX_DISTANCE=6
DEDUP_COMMON_PHOTO_MIN_LISTINGS=3
DEDUP_TITLE_IDENTICAL=0.90

TELEGRAM_BOT_TOKEN=<токен від @BotFather>
TELEGRAM_BOT_USERNAME=<username без @>
NOTIFICATION_DELIVERY_INTERVAL_SECONDS=15
TELEGRAM_MAX_MESSAGES_PER_CHAT_PER_RUN=10

JWT_SECRET_KEY=<openssl rand -hex 32>
ACCESS_TOKEN_TTL_SECONDS=900
REFRESH_TOKEN_TTL_SECONDS=2592000

MAX_ACTIVE_FILTERS_PER_USER=20
MIN_CHECK_INTERVAL_SECONDS=180

OLX_BASE_URL=https://www.olx.ua
OLX_TIMEOUT_SECONDS=15
OLX_MIN_REQUEST_INTERVAL_SECONDS=2
OLX_MAX_RETRIES=3

DICTIONARY_CACHE_TTL_SECONDS=604800
DICTIONARY_CACHE_RETENTION_SECONDS=7776000

NEXT_PUBLIC_API_URL=http://localhost:8000
API_INTERNAL_URL=http://api:8000
```

Скопіюй увесь цей блок (з реальними значеннями замість плейсхолдерів) у
поле секрету `PROD_ENV` як є — без лапок навколо, без Base64.

**Що обов'язково відрізняється від локального `.env`:**

- `ENVIRONMENT=prod` — на `local`/`dev` порожній `JWT_SECRET_KEY` тихо
  замінюється тимчасовим; на `prod` порожній `JWT_SECRET_KEY` **валить
  старт застосунку**, і це навмисна поведінка, не баг.
- `JWT_SECRET_KEY` — згенерований, не порожній:
  `openssl rand -hex 32`.
- `POSTGRES_PASSWORD` — стійкий, не `change-me` з прикладу.
- `DOMAIN` — справжній домен (не `localhost`), і рівно **голий хост, без
  схеми й слеша** (`ad-monitor.spread-monitor.xyz`, не
  `https://ad-monitor.spread-monitor.xyz` і не з завершальним `/`) — контейнери
  його вже не читають напряму (домен зашитий у роут Traefik на сервері), але
  значення йде в `CORS_ORIGINS`, `NEXT_PUBLIC_API_URL` і в зовнішню перевірку
  https на деплої, і розбіжність формату там ламає CORS мовчки.

> ⚠️ **Знак `$` у значенні з'їдається — це не про деплой, а про сам Compose.**
> Значення з `PROD_ENV` доїжджають на сервер байт у байт, але далі їх читає
> `docker compose`, а він робить у `.env` підстановку змінних. Перевірено на
> живому стеку: рядок `POSTGRES_PASSWORD=p$w'd"x` перетворюється всередині
> контейнера на `p'd"x` — `$w` розкрилося в порожній рядок (у логу при цьому
> є попередження `The "w" variable is not set`). Апострофи, лапки й зворотні
> слеші проходять нормально — ламає саме `$`.
>
> Практично: генеруй `POSTGRES_PASSWORD` і `JWT_SECRET_KEY` через
> `openssl rand -hex` (у hex немає `$`) — саме тому вони так і записані вище.
> Якщо `$` у значенні все-таки потрібен, подвой його: `pa$$word` дасть
> `pa$word`.

**Що туди НЕ треба класти.** `IMAGE_REGISTRY` і `IMAGE_TAG` — деплой сам
вирізає ці два рядки з `PROD_ENV`, якщо вони там є (`grep -vE` у кроці
«Зібрати бандл» у `deploy.yml`), і дописує свої: `IMAGE_REGISTRY` виводиться
з імені репозиторію, а `IMAGE_TAG` — це SHA коміту, що деплоїться. Тримати
їх у секреті нема сенсу — однаково перезапишуться, а плутанина, чому
значення в секреті «не працює», зайва.

**Як додати нову змінну потім.** Головна обіцянка цієї схеми: заходити на
сервер по SSH не треба. Відредагував секрет `PROD_ENV` у GitHub (додав
рядок) → пушнув будь-що в `main` (навіть порожній `--allow-empty` коміт, або
`workflow_dispatch` без нового коміту) → деплой перезбирає бандл із новим
`.env` і робить `prod-up` — Compose перечитає змінну на наступному старті
контейнера.

## 4. Перший живий прогін

Увесь `deploy.yml` до цього моменту жодного разу не виконувався — його
перевіряли `actionlint`, `shellcheck` і локальна симуляція з підміненим
реєстром, але не GitHub Actions і не справжній VPS. Тому перший push у `main`
варто відкрити в Actions і дивитися по кроках, а не переглядати підсумок.

### 4.1. Поки пайплайн іде: крок за кроком

Порядок нижче — це порядок виконання. Для кожного кроку: як виглядає успіх і
що найімовірніше зламається саме на ньому першого разу.

1. **Запуск узагалі з'явився.** У вкладці Actions — прогін `Deploy` із
   джобами `ci` → `meta` → `build (api)`, `build (web)` → `deploy`.
   *Якщо порожньо:* пуш пішов не в `main`, або Actions вимкнені в Settings.

   > Два пуші поспіль — нормально, що другий прогін якийсь час висить
   > `Queued`: група `deploy-production` не пускає два деплої одночасно. А
   > якщо пушів три, середній може стати `Cancelled` — GitHub тримає в черзі
   > лише один запуск. Це штатна поведінка, а не збій: у прод поїде
   > найновіший коміт.

2. **`ci`** — ті самі чотири джоби, що й на PR (`lint-api`, `test-api`, `web`,
   `compose-config`). Якщо PR був зелений, тут теж має бути зелено: деплой
   викликає той самий файл і віддає йому рівно `contents: read`, а більше
   цим джобам нічого й не треба.

3. **`meta`** — у логу рядок
   `образи: ghcr.io/omelya/olx-monitor-{api,web}:<sha>`. Власник **у нижньому
   регістрі** (`omelya`, не `Omelya`) — GHCR інший не приймає.

4. **`build (api)` і `build (web)`** — найдовший крок першого прогону: кеш
   `type=gha` порожній, тому `web` збирається з нуля (pnpm install + next
   build). Наступні прогони будуть у рази швидшими.
   *Найімовірніше падіння:* `denied: permission_denied` на push у GHCR.
   Причина зазвичай одна — пакет `olx-monitor-api`/`olx-monitor-web` уже
   існує в акаунті, створений руками, і не прив'язаний до цього репозиторію.
   Перший push, зроблений самим workflow, створює й прив'язує пакет сам;
   створений заздалегідь вручну — ні. Лікується в GitHub → Packages →
   Package settings → Manage Actions access → додати репозиторій.

5. **`deploy` → «Перевірити, що секрети деплою задані»** — очікується
   `Усі шість секретів на місці.` *Якщо червоне:* в анотації перелічені
   відсутні імена, заводяться за розділом 3.

6. **«Налаштувати SSH»** — очікується `SSH до <hostname> — ок, користувач deploy`.
   *Найімовірніші падіння, обидва першого разу:*
   - `Permission denied (publickey)` — у `authorized_keys` на сервері лежить
     не та половина ключа (треба `deploy_key.pub`), або файл/каталог із
     занадто широкими правами (`700` на `~/.ssh`, `600` на `authorized_keys`).
   - `Host key verification failed` — `SSH_KNOWN_HOSTS` знято не для тієї
     адреси. `ssh-keyscan` прив'язує запис до **імені, яким підключаються**:
     якщо в `SSH_HOST` домен, а keyscan робили по IP (чи навпаки), перевірка
     не зійдеться. Знімай keyscan рівно тим рядком, що лежить у `SSH_HOST`.

7. **«Перевірити оточення VPS»** — очікується
   `docker 27.x.y, compose 2.3x.y — ок`. *Якщо червоне:* текст скаже прямо —
   немає docker, немає доступу до демона (користувач не в групі `docker`),
   немає `make`, або Compose старший за 2.24 (розділ 2.1).

8. **«Зібрати бандл (4 файли)»** — очікується перелік із рівно чотирьох імен
   (`./.env`, `./Makefile`, `./docker-compose.yml`, `./docker-compose.prod.yml`)
   і рядок `Деплоїться: ghcr.io/omelya/olx-monitor-{api,web}:<sha>`. Реверс-проксі
   в бандлі немає — Traefik живе поза ним, на хості (розділ 2.8). Вмісту `.env`
   у логу немає й бути не повинно.

9. **«Розгорнути бандл на сервері»** — очікується `ls -la` каталогу деплою.
   *Якщо червоне:* каталог належить не деплой-користувачу (розділ 2.4).

10. **«Логін у GHCR на сервері»** — очікується `Login Succeeded`.
    *Якщо червоне:* `GHCR_PULL_TOKEN` без скоупу `read:packages` або протух.

11. **«Деплой»** — найдовший крок на сервері, іде п'ятьма позначками:
    - `▸ pull` — першого разу тягне ~0.5 ГБ. *Падіння:* `denied` /
      `manifest unknown` — токен не бачить приватного пакета, або джоба
      `build` насправді не запушила тег (звір SHA у логах `meta` і в GHCR).
    - `▸ migrate` — `alembic` друкує `Running upgrade ...`. *Падіння тут
      найнеприємніше:* база лишається в напівзастосованому стані, і
      `IMAGE_TAG`-відкат (розділ 5) її не полагодить.
    - `▸ up` — Compose створює контейнери.
    - `▸ health (зсередини мережі)` — `api /health → 200` і
      `web / (через мережу) → 200`. Рядки `спроба N/12 — стек ще
      піднімається` — норма: uvicorn стартує довше, ніж повертається `up -d`.
    - `▸ celery (worker, beat)` — `worker running 0` і `beat running 0`
      (третє число — лічильник рестартів). *Падіння на дешевому VPS
      найімовірніше через пам'ять:* postgres + redis + api + web + два
      celery-процеси на 1 ГБ RAM — це OOM-kill і цикл рестартів. Перевіряти
      `docker stats` і `dmesg | grep -i oom`; лікується swap-файлом або
      тарифом більше.
    - `▸ стан стека` — таблиця `docker compose ps`.
      **`bot` у стані `Exited (0)` — це норма, якщо `TELEGRAM_BOT_TOKEN`
      порожній**, і саме тому деплой на це не червоніє.

12. **«Зовнішня перевірка https»** — очікується `https://<домен>/ → 200`
    (або `307` на `/login`). Якщо `DOMAIN` у `PROD_ENV` не заданий або
    дорівнює `localhost`, крок друкує `::warning::` і чесно пропускається —
    прогін лишається зеленим.
    *Найімовірніше падіння першого разу:* A-запис ще не розійшовся, роут
    ще не зареєстрований у Traefik (розділ 2.8), або 80/443 закриті
    файрволом хостера (не тільки `ufw` — у багатьох є ще панель). Рядки
    `спроба N: код 000 — чекаю 15 с` нормальні перші пару разів: Traefik
    у цей момент бере сертифікат у Let's Encrypt через резолвер `le`.

    > ⚠️ **Не перезапускай цей крок наосліп.** Кожна невдала спроба — це ще
    > один похід Traefik у Let's Encrypt, а там ліміт: 5 однакових
    > сертифікатів на тиждень і 5 невдалих валідацій на годину. Спершу
    > полагодь DNS/роут/порти, потім тисни Re-run.

### 4.2. Після зеленого деплою — перевірити очима

- [ ] **Справжній Let's Encrypt, а не локальний CA.** Traefik — процес на
  хості, поза бандлом деплою і поза правами користувача `deploy`, тому логи
  дивляться прямо на сервері, під root (або sudo), не через `docker compose`
  бандла olx-monitor:

  ```bash
  ssh root@your-domain "docker logs traefik" | grep -i "certificate obtained successfully"
  ```

  У рядку поруч має стояти `acme-v02.api.letsencrypt.org` (продовий сервер
  Let's Encrypt), а не сторінка staging чи локальний CA — якщо резолвер `le`
  у static-конфізі Traefik колись переналаштують на staging тимчасово, тут
  це буде видно.

  ```bash
  curl -Iv https://your-domain.example.com 2>&1 | grep -i "issuer\|subject"
  ```

  > ⚠️ **Тижневий ліміт Let's Encrypt** — 5 однакових сертифікатів на
  > `(домен + SAN)` на тиждень, і 5 невдалих валідацій на годину. Це нікуди
  > не зникло після переїзду на Traefik — просто тепер сертифікати зберігає
  > `acme.json` у сховищі Traefik (`/root/traefik`), а не том `caddy-data`.
  > **Не чіпай це сховище наосліп** — за кілька випадкових перевипусків
  > підряд домен потрапляє в rate limit на тиждень, і це зачепить будь-який
  > інший сервіс на тому самому Traefik, не тільки olx-monitor.

- [ ] **Порти дійсно закриті ззовні.** Із клієнтської машини (не з самого
  сервера — там усе видно у внутрішній мережі):

  ```bash
  for port in 8010 3030 5432 6379; do
    nc -zv -w3 your-domain.example.com "$port" && echo "!!! $port ВІДКРИТИЙ" || echo "$port закритий — ок"
  done
  ```

  Усі чотири мають дати `Connection refused`/timeout — вони опубліковані
  лише на `127.0.0.1` (розділ 2.6), і ззовні їх не видно ніяк, навіть якщо
  файрвол VPS для них відкритий. Якщо хоч один відкритий — перевір
  `docker compose ... ps` (чи не заліз старий override) і саму публікацію
  портів у `docker-compose.prod.yml`.

- [ ] `make prod-ps` — `postgres`, `redis`, `api`, `worker`, `beat`, `web` в
      `Up`, жоден не `Restarting`. Проксі в цьому списку немає — Traefik не
      частина стека olx-monitor, перевіряється окремо (`docker ps` на хості
      або `systemctl status traefik`, залежно як він розгорнутий).
      **`bot` у `Exited (0)` — норма, поки не заданий `TELEGRAM_BOT_TOKEN`**;
      після того як токен з'явиться в `PROD_ENV` і пройде наступний деплой,
      він теж має бути `Up`.
- [ ] **Воркер справді працює, а не просто «running».** Деплой перевіряє, що
      контейнери живі; що вони при цьому щось роблять — видно в логах:

      ```bash
      make prod-logs s=beat     # «Scheduler: Sending due task schedule-due-filters»
      make prod-logs s=worker   # «Task app.tasks.polling... succeeded»
      ```

      Порожній лог воркера при живому `beat` означає, що задачі не доходять
      через брокер — дивись `redis`.
- [ ] `curl -I https://your-domain.example.com/` — `200` або `307` (редірект
      на `/login`), не `502`.

## 5. Діагностика

| Симптом | Ймовірна причина | Що зробити |
| --- | --- | --- |
| Деплой червоний на кроці `prod-migrate` | Помилка в новій міграції, або база недоступна | `ssh` на сервер → `make prod-logs s=migrate`, перевір `docker compose ... ps postgres` |
| `prod-pull` не може дістати образ (401/403/`manifest unknown`) | `GHCR_PULL_TOKEN` протух/без `read:packages`, або образ не збудувався (перевір джобу `build` в Actions) | Перевипусти PAT з правильним скоупом; перевір, що `build` у GitHub Actions дійсно зелена й запушила тег |
| **404 від Traefik на домені** | Роутер `ad-monitor` не піднявся: файл не скопійований у `/root/traefik/dynamic/`, або `entryPoints`/`certResolver` в ньому не збігаються зі static-конфігом Traefik — тоді він мовчки ігнорує роутер, без помилки в лог (розділ 2.8) | Перевір, що `/root/traefik/dynamic/ad-monitor.yml` існує і збігається з `deploy/traefik/ad-monitor.yml` у репо; звір `entryPoints`/`certResolver` із `/root/traefik/traefik.yml`; `docker logs traefik` |
| **502 від Traefik** | Роутер живий, але бекенд (`web`, `127.0.0.1:3030`) не слухає — контейнер не піднявся або впав healthcheck-ланцюжок | `ss -ltnp \| grep -E ':3030\|:8010'` на самому VPS — має бути обидва; якщо немає, `make prod-logs s=web`, `make prod-ps` — шукай контейнер не в `Up` |
| **Сертифікат від local CA замість Let's Encrypt** | `DOMAIN` у `PROD_ENV` порожній/дорівнює `localhost`, або ACME-запит Traefik провалився (DNS ще не розійшовся, чи вичерпаний тижневий ліміт LE) і лишився старий/самопідписаний сертифікат | `curl -Iv https://домен \| grep -i issuer`; `docker logs traefik` на предмет помилок ACME; `dig +short A домен`; якщо ліміт — почекати тиждень |
| Стара версія Compose — оверлей не читається | На сервері оновили ОС, але не плагін Compose | Крок «Перевірити оточення VPS» у `deploy.yml` ловить це заздалегідь і валить деплой з поясненням — онови за розділом 2.1 |
| Один із сервісів olx-monitor у циклі рестартів | Найчастіше — відсутня/невалідна змінна в `PROD_ENV`, або нестача пам'яті (розділ нижче про celery) | `make prod-logs s=<сервіс>` |
| Деплой червоний на `▸ celery`: `celery не піднявся за ~2 хв` або `celery у циклі рестартів` | Або новий образ не стартує (помилка імпорту, невалідна змінна), або на сервері закінчилась пам'ять і воркера вбиває OOM | Крок сам друкує `logs --tail=50` обох сервісів — дивись їх першими; далі `docker stats`, `dmesg \| grep -i oom`. Сайт при цьому працює, тому симптом ззовні непомітний: не «фільтри не опитуються», а тиша |
| `bot` у `Exited (0)`, і це турбує | Порожній `TELEGRAM_BOT_TOKEN` — штатний стан, деплой на нього не червоніє навмисно | Додай токен у `PROD_ENV` і зроби пуш (або `workflow_dispatch`) — на наступному деплої `bot` підніметься |

**Rollback свідомо не автоматизований** — його немає в `deploy.yml`. Ручний
відкат на попередній коміт **зачіпає лише образи olx-monitor і не чіпає
Traefik узагалі** — рестарт чи будь-яка дія над Traefik для нього не
потрібні, бо роут (`/root/traefik/dynamic/ad-monitor.yml`) не залежить від
`IMAGE_TAG`:

```bash
ssh deploy@your-domain
cd /opt/olx-monitor
sed -i 's/^IMAGE_TAG=.*/IMAGE_TAG=<попередній_SHA>/' .env
make prod-pull && make prod-up
```

Попередні SHA видно в тегах образів у GHCR (Packages репозиторію) або в
історії `main` (`git log --oneline`). Це підміняє лише образи —
**міграції так не відкочуються.** Якщо проблемний коміт містив міграцію,
яка ламає сумісність зі старим кодом, `IMAGE_TAG`-відкат не допоможе:
доведеться писати компенсуючу міграцію або `make downgrade` руками, з
розумінням, які дані це зачепить.

## 6. Повсякденна експлуатація

Усе — через цілі `prod-*` з `Makefile` (перевірено `make help`):

```bash
make prod-ps                # статус сервісів
make prod-logs               # логи всього стека
make prod-logs s=web         # логи одного сервіса
make prod-health              # /health в API і сторінка web, зсередини мережі
make prod-down                 # зупинити стек (дані в томах лишаються)
```

Зайти в psql чи redis-cli — той самий образ postgres/redis, що й у
dev-цілях `Makefile`, працює й тут:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec postgres psql -U olx -d olx_monitor
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec redis redis-cli
```

Перезапустити один сервіс (напр. після ручної зміни `.env`):

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --no-deps worker
```

**Бекапи БД — поза скоупом цієї місії.** Зараз дані живуть лише в томі
`postgres` на самому VPS: якщо диск загине, дані втрачені без жодної копії.
Це прийнятний ризик для MVP, але відкладений — варто повернутися до
`pg_dump` за розкладом (cron + вивантаження кудись поза сервер) раніше, ніж
з'явиться перший реальний користувач, якому важливо не втратити фільтри й
історію сповіщень.

---

## Перевірка цього документа

Секрети, згадані тут, звірені грепом по `.github/workflows/`:

```
$ grep -rhoE 'secrets\.[A-Z_]+' .github/workflows/*.yml | sort -u
secrets.GHCR_PULL_TOKEN
secrets.GITHUB_TOKEN
secrets.PROD_ENV
secrets.SSH_HOST
secrets.SSH_KNOWN_HOSTS
secrets.SSH_PORT
secrets.SSH_PRIVATE_KEY
secrets.SSH_USER

$ grep -rhoE 'vars\.[A-Z_]+' .github/workflows/*.yml | sort -u
vars.DEPLOY_DIR
```

Усі вісім значень — у таблиці розділу 3 (`GITHUB_TOKEN` описаний окремо як
вбудований, не як секрет, що треба заводити). Жодного секрету «зі стелі».

`make`-цілі, згадані тут (`prod-pull`, `prod-migrate`, `prod-up`,
`prod-down`, `prod-ps`, `prod-logs`, `prod-health`), звірені з
`make help` — усі присутні в `Makefile`.

`scripts/bootstrap-vps.sh` пройшов `bash -n` і `shellcheck --severity=warning`
без зауважень.

Віддалені скрипти з `deploy.yml` (їх `actionlint` не бачить — для нього це
просто текст усередині `run:`) витягнуті з heredoc-ів і прогнані через
`bash -n` і `shellcheck --severity=style` у `debian:bookworm-slim`, а не на
macOS: `sort -V`, `grep` і `sed` там інші, і саме на сервері має зійтися
порівняння версій Compose.

Перевірка `▸ celery` з розділу 4.1 прогнана на живому стеку (локальний
`registry:2` замість GHCR, решта — справжній прод-контур): здоровий стек дає
зелене, зламаний `worker` — червоне за ~30 с, зупинений `worker` — червоне за
~2 хв, а порожній `TELEGRAM_BOT_TOKEN` (тобто `bot` у `Exited (0)`) лишається
зеленим.

Чесно: реального VPS під рукою не було, тому розділи 2–4 — це перевірена
логіка (версії, теги, порти, здобуті прямо з конфігів і коду workflow), а
не прогнаний наживо сценарій. Перший реальний прогін бандла на живому
сервері — той момент, коли варто звірити цей документ ще раз і поправити,
де він розійшовся з реальністю (особливо назви пакетів на конкретному
дистрибутиві в 2.1, якщо це не Ubuntu/Debian).
