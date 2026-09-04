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
      → make prod-pull → make prod-migrate → make prod-up
      → звірка образів: запущені контейнери мають бути на задеплоєному IMAGE_TAG
      → make prod-health
      → перевірка celery: worker і beat running і не в циклі рестартів
      → зовнішня перевірка https://$DOMAIN/ (TLS і маршрутизацію робить спільний
        Traefik на хості, поза цим бандлом)
      → маркер ▸▸ DEPLOY-SCRIPT-COMPLETE: раннер звіряє, що скрипт добіг до кінця
```

**Що означає зелений деплой.** П'ять тверджень: міграції застосовані, **усі
чотири контейнери (`api`, `web`, `worker`, `beat`) справді крутяться на образах
із задеплоєним тегом**, `api` віддає `/health`, `web` рендериться через
внутрішню мережу, і `worker` із `beat` живі (running і без нових рестартів за
вікно спостереження). Останнє перевіряється окремо від `make prod-health`
навмисно: `prod-health` дивиться лише на api і web, тобто на те, що видно
ззовні, — а мертвий celery ззовні не видно ніяк, сайт відкривається як завжди,
просто фільтри перестають опитуватися.

> ⚠️ Друге твердження з'явилося не від хорошого життя. До нього зелений деплой
> означав «команди відпрацювали», а не «нова версія жива»: один із деплоїв
> застосував міграції, лишив контейнери на **старому** образі й зазеленів. Тому
> тепер після `prod-up` крок звіряє `IMAGE_TAG` з `.env` із образами
> **фактично запущених** контейнерів, а віддалений скрипт друкує в кінці маркер
> `▸▸ DEPLOY-SCRIPT-COMPLETE`, відсутність якого валить деплой. Перевірка
> маркера — саме на **вміст виводу**, а не на код виходу: у тому інциденті `ssh`
> повернув чесний нуль (див. обидва рядки в розділі 5).

Чого зелений деплой **не** гарантує: що працює Telegram-бот (без
`TELEGRAM_BOT_TOKEN` він штатно виходить з кодом 0, і деплой це не червонить —
див. розділ 4.1), що воркер справді достукався до OLX, і що сертифікат
випустив саме Let's Encrypt, а не локальний CA (це перевіряється руками,
розділ 4.2). Сертифікат і TLS тепер узагалі поза бандлом деплою — їх видає
спільний Traefik на хості, який деплой не рестартує й не чіпає.

> ⚠️ Домен `ad-monitor.spread-monitor.xyz` стоїть **за проксі Cloudflare**, і
> це змінює три речі нижче: перевірку сертифіката (публічний `curl` показує
> сертифікат CF, а не Traefik), поведінку ACME (тип челенджу вирішує, чи
> випуститься сертифікат узагалі) і сенс кодів `502`/`521`/`522` на домені.
> Усе разом — у розділі 2.9.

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

> 🔴 **Потрібен Docker Compose ≥ 2.24.4 — саме `.4`, а не просто 2.24.**
> `docker-compose.prod.yml` використовує два YAML-теги: `!reset` (зняти
> `build:` з базового файла) і `!override` (замінити, а не доповнити, `ports:`
> в `api` і `web`). `!reset` справді з'явився у 2.24.0, а от **`!override` —
> лише у 2.24.4**.
>
> Найгірше тут не те, що на 2.24.0–2.24.3 щось не працює, а **як саме** воно
> не працює: Compose не падає й навіть не попереджає про невідомий тег — він
> **мовчки зливає списки портів**. Поряд із `127.0.0.1:8010` лишається
> `0.0.0.0:8000` з базового файла, і те саме з `3030`/`3000`. Тобто `api` і
> `web` світять у інтернет **повз Traefik і повз TLS**, а `docker compose
> config` на це не скаржиться жодним рядком.
>
> Виміряно на офіційних бінарниках `docker/compose` (той самий репозиторій
> файл, `DOMAIN=example.invalid`, `config --format json`):
>
> ```
> 2.24.0   api=[0.0.0.0:8000, 127.0.0.1:8010]   web=[0.0.0.0:3000, 127.0.0.1:3030]
> 2.24.1   api=[0.0.0.0:8000, 127.0.0.1:8010]   web=[0.0.0.0:3000, 127.0.0.1:3030]
> 2.24.2   api=[0.0.0.0:8000, 127.0.0.1:8010]   web=[0.0.0.0:3000, 127.0.0.1:3030]
> 2.24.3   api=[0.0.0.0:8000, 127.0.0.1:8010]   web=[0.0.0.0:3000, 127.0.0.1:3030]
> 2.24.4   api=[127.0.0.1:8010]                 web=[127.0.0.1:3030]      ← перша здорова
> 2.24.5   api=[127.0.0.1:8010]                 web=[127.0.0.1:3030]
> 2.24.6   api=[127.0.0.1:8010]                 web=[127.0.0.1:3030]
> ```
>
> Джоба `compose-config` у `ci.yml` цього **не зловить у принципі**: вона
> рендерить конфіг тим Compose, що стоїть на раннері GitHub, а він завжди
> свіжий. Єдине місце в пайплайні, де перевіряється версія **на сервері**, —
> крок «Перевірити оточення VPS» у `deploy.yml`; там і стоїть `2.24.4`.
> `scripts/bootstrap-vps.sh` вимагає ту саму версію.

Перевірити поточну версію:

```bash
docker compose version --short
```

Якщо `docker` узагалі немає, або версія Compose нижча за `2.24.4` — типова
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

docker compose version --short   # має бути >= 2.24.4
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

Очікується, що обидва порти тримає процес Traefik у `network_mode: host`.

> ⚠️ **Ім'я контейнера Traefik залежить від того, як його підняли**, і на це
> легко напоротися при `docker ps | grep`. `container_name: traefik` дає рівно
> `traefik`, а звичайний `docker compose up` у `/root/traefik` — назву
> `traefik-traefik-1` (проєкт-сервіс-індекс). Перевірка живого Traefik у
> `scripts/bootstrap-vps.sh` приймає обидві форми (плюс `traefik_traefik_1` від
> Compose v1); раніше вона матчила лише перше ім'я й на живому сервері давала
> хибне «Traefik не знайдено» разом із порадою піднімати його руками.

Якщо натомість на 80/443 сидить `apache2` чи `nginx` —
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

### 2.6. Файрвол: 22 завжди, 80/443 — разом із першим `ufw enable`

> 🔴 **Найдорожча помилка в цьому розділі — увімкнути ufw з єдиним дозволеним
> `22/tcp`.** `ufw enable` ставить `DEFAULT_INPUT_POLICY=DROP`: рівно в цю
> мить усе, чого немає в списку, перестає бути доступним ззовні. Traefik
> піднятий із `network_mode: host`, тобто слухає прямо в мережевому просторі
> хоста, і його трафік іде через ланцюг `INPUT` — той самий, який фільтрує
> ufw. Наслідок: лягають **усі** сайти на цьому VPS, не тільки цей сервіс, і
> причина максимально неочевидна (контейнери живі, `docker ps` зелений,
> `ss -ltnp` показує зайняті 80/443).
>
> Звична підказка «ufw усе одно не бачить docker» тут **не працює**: вона
> стосується published-портів bridge-мереж — ті йдуть через ланцюг `DOCKER` і
> ufw справді обходять. `network_mode: host` — інший випадок.
>
> Відтворено на чистій Debian 12 із вимкненим ufw: лістенер на `:80` віддавав
> `HTTP 200` до кроку з файрволом і `curl: (28) timeout` після.

Правильна послідовність — 80/443 **разом** із увімкненням, одним заходом:

```bash
sudo apt-get install -y ufw
sudo ufw allow 22/tcp                # SSH — інакше замкнеш себе зовні
sudo ufw allow 80/tcp                # ← Traefik, інваріант VPS
sudo ufw allow 443/tcp               # ← Traefik, інваріант VPS
sudo ufw allow 443/udp               # ← Traefik, HTTP/3
sudo ufw enable
sudo ufw status verbose
```

`scripts/bootstrap-vps.sh` робить рівно це і розрізняє два випадки:

- **ufw ще вимкнений** — скрипт відкриває `22/tcp` *і* `80/443` (з коментарем
  `Traefik: інваріант VPS, не цього сервісу`), і лише тоді вмикає файрвол.
  80/443 справді належать Traefik і всьому хосту, а не цьому сервісу — але
  власником **наслідку** стає той, хто натиснув `enable`.
- **ufw уже активний** — скрипт не чіпає чужі правила взагалі, лише звіряє,
  що `80/tcp`, `443/tcp` і `443/udp` у списку є, і друкує попередження, якщо
  когось із них немає (без попередження людина побачила б тільки «сайт не
  відкривається»).

**8010 (api) і 3030 (web) відкривати не треба і не можна** — і це не
недогляд, а весь сенс контуру. `docker-compose.prod.yml` публікує їх лише на
loopback (`127.0.0.1:8010`, `127.0.0.1:3030`), а `compose-config` у `ci.yml`
на кожному PR рендерить фінальний конфіг і падає, якщо хоч один біндинг не
`127.0.0.1`. Відкритий 8010/3030 у файрволі поверх loopback-публікації в
Compose нічого не додає, окрім зайвої поверхні атаки, якщо хтось випадково
зніме `!override` в майбутньому PR.

> ⚠️ **8000 і 3000 — це порти ВСЕРЕДИНІ контейнерів, на хості їх немає.**
> Плутанина коштує дорого, бо команда виглядає правдоподібно і мовчки
> перевіряє не те:
>
> ```bash
> sudo ss -ltnp | grep -E ':8000|:3000'    # ❌ на VPS не покаже нічого
> sudo ss -ltnp | grep -E ':8010|:3030'    # ✅ саме ці порти на хості
> ```
>
> Порожній вивід першої команди — **норма**, а не ознака поламаного стека:
> `8000`/`3000` слухають uvicorn і Next.js у своїх мережевих просторах, а на
> хост Compose віддає їх під іншими номерами й рівно на loopback
> (`127.0.0.1:8010` і `127.0.0.1:3030` — див. `ports:` у
> `docker-compose.prod.yml`). Правильний очікуваний вигляд другої команди —
> два рядки, обидва з адресою `127.0.0.1`, жодного `0.0.0.0` і жодного `*`.

### 2.7. DNS — до першого деплою

A-запис домену повинен вказувати на сервер **раніше**, ніж запуститься
перший деплой:

```bash
dig +short A your-domain.example.com
```

> ⚠️ **Для `ad-monitor.spread-monitor.xyz` ця команда поверне НЕ IP VPS.**
> Домен стоїть за проксі Cloudflare, тому `dig` віддає anycast-адреси CF
> (виміряно: `188.114.97.10`, `188.114.96.10`). Це не помилка DNS — так і має
> бути за помаранчевої хмари. Справжній IP сервера доведеться взяти в панелі
> хостера; він знадобиться для перевірок origin у розділах 2.9 і 4.2.

Traefik випускає сертифікат Let's Encrypt через резолвер `le` при першому
запиті до роуту `ad-monitor`. Якщо DNS ще не резолвиться на цей сервер,
ACME-запит провалиться, і крок «Зовнішня перевірка https» у `deploy.yml`
почервоніє (хоч сам стек olx-monitor буде піднятий).

**Тип ACME-челенджу тут навмисно не названий.** Він заданий у static-конфігу
Traefik, якого немає в цьому репо, і за проксі Cloudflare саме від нього
залежить, чи випуститься сертифікат узагалі (TLS-ALPN-01 за помаранчевою
хмарою не спрацює ніколи). Як з'ясувати поточний тип і що робити далі —
розділ 2.9.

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

**Забути цей крок тепер не тихо.** Оскільки файл не входить у бандл деплою,
його відсутність (або стара «гола» версія без middleware'ів) раніше не давала
жодного сигналу: сайт відкривався, просто без HSTS і решти заголовків. Тепер
кожен деплой перевіряє це з самого VPS — крок «Роут у Traefik і
security-заголовки (некритично)», розділ 4.1, пункт 12. Він **не валить
деплой**, лише пише `::warning::` — `/root/traefik` не належить цьому
пайплайну, і червоний деплой на чужій території навчив би тиснути Re-run.

Заразом номер порту в цьому файлі звіряється статично, на кожному PR: джоба
`compose-config` у `ci.yml` (перевірка 7) падає, якщо `url:` у ньому розійшовся
з тим, що публікує прод-оверлей. Без неї зміна порту `web` дала б зелений CI,
зелений деплой (`make prod-health` б'є вже в новий порт) — і `502` на домені,
уже **після** застосованих міграцій.

### 2.9. Домен за проксі Cloudflare — що це змінює

Домен `ad-monitor.spread-monitor.xyz` **проксується Cloudflare** (помаранчева
хмара), а не просто резолвиться в IP VPS. Це не припущення — це видно ззовні
однією командою, і саме так це варто перевіряти:

```bash
dig +short A ad-monitor.spread-monitor.xyz
# 188.114.97.10
# 188.114.96.10   ← anycast-адреси Cloudflare, а не IP твого VPS

curl -sSI https://ad-monitor.spread-monitor.xyz/ | grep -iE 'server:|cf-ray:'
# server: cloudflare
# cf-ray: a2c10a4b9bc625c0-VIE
```

Конкретні октети в `dig` плавають між замірами (той самий домен віддавав і
`188.114.96.0/97.0`) — це нормально для anycast, і звіряти їх напам'ять не
треба. Ознака саме така: адреси з мережі Cloudflare `188.114.96.0/24`
(або будь-якої іншої CF), а не той IP, який видав хостер VPS.

`server: cloudflare` + наявність `cf-ray` = відповідь віддав край CF. Якщо
`dig` покаже справжній IP VPS і в заголовках не буде `cf-ray` — проксі
вимкнено (сіра хмара), і весь цей розділ можна пропустити: тоді браузер
ходить прямо в Traefik.

Наслідок, який ламає інтуїцію: **між браузером і Traefik тепер два різні
TLS-з'єднання** (браузер↔CF і CF↔origin), два різні сертифікати, і публічний
`curl` бачить лише перший із них. Через це три речі в цьому документі
працюють не так, як здається: перевірка сертифіката (розділ 4.2),
security-заголовки (нижче) і зовнішня перевірка https на деплої.

#### Режим SSL/TLS у Cloudflare — має бути Full (strict), не Flexible

Перемикається в панелі CF: **SSL/TLS → Overview → Encryption mode**.

🔴 **Flexible — найнебезпечніший варіант, і він тихо ламає весь сайт.** У
цьому режимі CF ходить в origin по **plain HTTP на :80**. Роутер `ad-monitor`
живе рівно на entryPoint `websecure` (розділ 2.8), а редірект http→https
налаштований глобально на рівні entryPoint. Тобто CF прийде по http, Traefik
відповість редіректом на https, CF піде за ним — і знову прийде в origin по
http. Це **нескінченна петля** (`ERR_TOO_MANY_REDIRECTS` у браузері).

Потрібен **Full (strict)** (CF ходить в origin по https і перевіряє
сертифікат — саме те, що видає Traefik) або як мінімум **Full** (по https,
без перевірки сертифіката).

**Як перевірити ззовні, без доступу до панелі CF** — за симптомами:

```bash
# 1. Скільки редіректів до кінцевої сторінки. Здорово = 0 або 1.
curl -sS -o /dev/null -L --max-redirs 5 \
  -w 'final=%{http_code} url=%{url_effective} redirects=%{num_redirects}\n' \
  https://ad-monitor.spread-monitor.xyz/
```

- `final=200 ... redirects=1` (307 на `/login`) — режим Full або Full (strict),
  усе гаразд. Це поточний виміряний стан.
- `curl: (47) Maximum (5) redirects followed`, а в ланцюжку повторюється той
  самий URL — режим **Flexible**, сайт зламаний. Перемикай на Full (strict).

#### ACME через Cloudflare: тип челенджу вирішує все

Резолвер `le` описаний у **static-конфігу Traefik**, якого немає в цьому репо
(`/root/traefik/`, чужа територія — розділ 2.5). Від типу челенджу залежить,
чи випуститься сертифікат узагалі:

| Тип челенджу | За проксі CF | Чому |
| --- | --- | --- |
| **HTTP-01** | зазвичай працює | CF проксює :80 і пропускає `/.well-known/acme-challenge/*` в origin. **АЛЕ** якщо в CF увімкнено «Always Use HTTPS», челендж перетворюється на редірект, і валідація падає |
| **TLS-ALPN-01** | 🔴 **не працює взагалі** | CF термінує TLS сам; ALPN-розширення, яким Let's Encrypt перевіряє домен, до origin не доходить у принципі |
| **DNS-01** | працює завжди | валідація йде через TXT-запис у DNS, проксі на неї не впливає |

🔴 Найгірший сценарій: **TLS-ALPN-01 + помаранчева хмара = сертифікат НІКОЛИ
не випуститься**, скільки не перезапускай. І кожна спроба їсть ліміт Let's
Encrypt (5 невдалих валідацій на годину), тобто «спробую ще раз» тут активно
шкодить.

**Як з'ясувати поточний тип челенджу** — на самому VPS, під root:

```bash
# 1. Static-конфіг: шукати блок certificatesResolvers.le
grep -A8 -i 'certificatesresolvers' /root/traefik/traefik.yml

# 2. Якщо traefik.yml немає — резолвер може бути заданий прапорцями в
#    compose-файлі самого Traefik:
grep -i 'acme\|certificatesresolvers' /root/traefik/docker-compose.yml

# 3. Що Traefik реально робить — видно в логу:
docker logs traefik 2>&1 | grep -i acme | tail -20

# 4. Версія (набір прапорців у v2 і v3 різний):
docker exec traefik traefik version
```

У виводі кроків 1–2 шукай рівно один із трьох ключів:
`httpChallenge` / `tlsChallenge` / `dnsChallenge`
(або прапорці `--certificatesresolvers.le.acme.httpchallenge`,
`.tlschallenge`, `.dnschallenge`).

**Розвилка за результатом:**

- **`httpChallenge`** — перевір, що `/.well-known/acme-challenge/*` не
  редіректиться на краю CF:

  ```bash
  curl -sS -o /dev/null -w 'code=%{http_code} redirect=%{redirect_url}\n' \
    'http://ad-monitor.spread-monitor.xyz/.well-known/acme-challenge/probe'
  ```

  `code=404` без `redirect` — добре: запит дійшов до origin, а 404 очікуваний
  (такого токена справді немає). Це поточний виміряний стан.
  `code=301`/`308` з `redirect=https://…` — спрацював «Always Use HTTPS» у CF,
  челендж не пройде. Лікується правилом-винятком у CF (Page Rule / Configuration
  Rule на шлях `/.well-known/acme-challenge/*` з вимкненим «Always Use HTTPS»)
  або переходом на DNS-01.
- **`tlsChallenge`** — за помаранчевою хмарою сертифікат не випуститься
  ніколи. Варіанти рівно два: перейти на DNS-01 (для CF є вбудований провайдер
  `cloudflare` — потрібен API-токен), або вимкнути проксі для цього
  піддомену (сіра хмара). Перше рішення — на власника Traefik, друге — на
  власника DNS.
- **`dnsChallenge`** — проксі ні до чого; якщо сертифікат не випустився,
  причина в токені провайдера або в правах, дивись `docker logs traefik`.

> ⚠️ **Static-конфіг Traefik — чужа територія.** Він належить усьому VPS, а не
> цьому сервісу, і на ньому можуть висіти сусідні домени. Не міняй його
> наосліп: спершу з'ясуй поточний тип челенджу командами вище, потім
> узгоджуй зміну з власником Traefik. Цей документ не стверджує, що там
> лежить, — він дає перевірку і розвилку.

#### Security-заголовки мають доїхати до браузера, а не лише до CF

HSTS, `X-Frame-Options`, `X-Content-Type-Options` і `Referrer-Policy` ставить
middleware `ad-monitor-security-headers` у
[`deploy/traefik/ad-monitor.yml`](../deploy/traefik/ad-monitor.yml)
(розділ 2.8). CF може додавати свої заголовки або переписувати чужі —
наприклад, увімкнений у панелі HSTS чи Transform Rule на response headers.
Тому перевіряти треба **обидва боки** й порівнювати:

```bash
# 1. Що бачить браузер (через край CF):
curl -sSI https://ad-monitor.spread-monitor.xyz/ | tr -d '\r' \
  | grep -iE '^(strict-transport-security|x-frame-options|x-content-type-options|referrer-policy):' \
  | sort

# 2. Те саме прямо з origin, повз CF (<IP_VPS> — справжній IP сервера,
#    його dig уже не покаже, бо домен за проксі; візьми в панелі хостера):
curl -sSI --resolve "ad-monitor.spread-monitor.xyz:443:<IP_VPS>" \
  https://ad-monitor.spread-monitor.xyz/ | tr -d '\r' \
  | grep -iE '^(strict-transport-security|x-frame-options|x-content-type-options|referrer-policy):' \
  | sort
```

Виводи збіглися — Traefik ставить заголовки, і вони доїжджають до браузера
незмінними. Розійшлись — причина **в Cloudflare**, а не в Traefik, і правити
треба в панелі CF; міняти `ad-monitor.yml` у цьому випадку марно.

Поточний виміряний стан першої команди (усі чотири на місці):

```
referrer-policy: strict-origin-when-cross-origin
strict-transport-security: max-age=31536000; includeSubDomains
x-content-type-options: nosniff
x-frame-options: DENY
```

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

SMTP_HOST=smtp.resend.com
SMTP_PORT=587
SMTP_SECURITY=starttls
SMTP_USERNAME=resend
SMTP_PASSWORD=<API-ключ Resend>
EMAIL_FROM=OLX Monitor <onboarding@resend.dev>
PUBLIC_WEB_URL=https://ad-monitor.spread-monitor.xyz
EMAIL_MAX_MESSAGES_PER_ADDRESS_PER_RUN=3

VAPID_PUBLIC_KEY=<make vapid-keys>
VAPID_PRIVATE_KEY=<make vapid-keys>
VAPID_SUBJECT=mailto:you@example.com
WEBPUSH_TTL_SECONDS=14400
WEBPUSH_MAX_MESSAGES_PER_SUBSCRIPTION_PER_RUN=10

JWT_SECRET_KEY=<openssl rand -hex 32>
ACCESS_TOKEN_TTL_SECONDS=900
REFRESH_TOKEN_TTL_SECONDS=2592000

LOGIN_RATE_LIMIT_PER_IP=20
LOGIN_RATE_LIMIT_PER_ACCOUNT=8
REGISTER_RATE_LIMIT_PER_IP=5
REGISTER_RATE_LIMIT_PER_ACCOUNT=3

MAX_ACTIVE_FILTERS_PER_USER=10
MAX_ACTIVE_WATCHES_PER_USER=20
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
- `PUBLIC_WEB_URL` — **`https://` + той самий домен**, а не `localhost`. Це
  адреса, з якої збираються посилання в листах (підтвердження адреси, відписка);
  лист відкривають на телефоні, де сесії немає, тож localhost там веде в нікуди.
- `SMTP_*` — реальні дані Resend (`smtp.resend.com`, `587`, `starttls`, логін
  `resend`, пароль — API-ключ). Порожній `SMTP_HOST` — теж штатний стан: канал
  «пошта» просто недоступний, решта стека працює. На проді `docker-compose.override.yml`
  не підхоплюється, тож Mailpit сюди не підставиться — або Resend, або нічого.
- `VAPID_*` — згенеровані `make vapid-keys` **один раз** і незмінні далі: пара
  прив'язується до всіх наявних підписок, і заміна ламає їх усі (розділ про
  web-push у [README](../README.md)). `VAPID_PRIVATE_KEY` — справжній секрет.
  Порожні — штатний стан, канал `webpush` тоді недоступний.

> `MAILPIT_HTTP_PORT` у `PROD_ENV` не потрібен: Mailpit живе тільки в
> `docker-compose.override.yml`, а прод-контур цей файл не читає взагалі.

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

> ✅ **Станом на 2026-08-16 сервіс уже живий на проді.** Виміряно ззовні:
> `https://ad-monitor.spread-monitor.xyz/` віддає `307` на `/login`, який
> відповідає `200`; security-заголовки від Traefik на місці. Тобто розділ
> нижче — це вже не «перший прогін наосліп», а опис того, що спрацювало, і
> чек-лист для наступних деплоїв.

Сам `deploy.yml` при цьому перевіряли `actionlint`, `shellcheck` і локальна
симуляція з підміненим реєстром. Перший push у `main` усе одно варто відкрити
в Actions і дивитися по кроках, а не переглядати підсумок.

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
   немає `make`, або Compose старіший за **2.24.4** (розділ 2.1 — там і
   пояснення, чому саме `.4`, і чим небезпечні 2.24.0–2.24.3).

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
    - `▸ health (по loopback, із самого VPS)` — рівно два рядки,
      `api  http://127.0.0.1:8010/health → 200` і
      `web  http://127.0.0.1:3030/       → 200` (це `make prod-health`, він
      б'є саме в ті адреси, які публікує оверлей). Рядки `спроба N/12 — стек
      ще піднімається` — норма: uvicorn стартує довше, ніж повертається
      `up -d`.
    - `▸ celery (worker, beat)` — `worker running 0` і `beat running 0`
      (третє число — лічильник рестартів). *Падіння на дешевому VPS
      найімовірніше через пам'ять:* postgres + redis + api + web + два
      celery-процеси на 1 ГБ RAM — це OOM-kill і цикл рестартів. Перевіряти
      `docker stats` і `dmesg | grep -i oom`; лікується swap-файлом або
      тарифом більше.
    - `▸ стан стека` — таблиця `docker compose ps`.
      **`bot` у стані `Exited (0)` — це норма, якщо `TELEGRAM_BOT_TOKEN`
      порожній**, і саме тому деплой на це не червоніє.

12. **«Роут у Traefik і security-заголовки (некритично)»** — очікується
    `роут Traefik на місці: origin → 307, усі чотири security-заголовки
    присутні (перевірено повз Cloudflare)`. Крок стукає з **самого VPS** у
    `127.0.0.1:443` через `--resolve`, тобто в Traefik напряму, повз край CF —
    інакше сигнал був би недостовірний: Cloudflare уміє і додавати HSTS сам, і
    переписувати чужі заголовки (розділ 2.9), і публічна відповідь могла б
    бути зеленою при повністю голому origin.

    Крок **ніколи не валить деплой** — тільки `::warning::`, бо
    `/root/traefik` не належить цьому пайплайну. Три варіанти попереджень:
    - `Traefik відповів 404 на Host: …` — файл роуту не покладений на сервер
      (розділ 2.8);
    - `origin віддав 307, але без заголовків: …` — на сервері лежить стара
      «гола» версія роуту без middleware'ів: сайт працює, але **без HSTS,
      nosniff, X-Frame-Options і Referrer-Policy**. Це рівно та мовчазна
      деградація безпеки, заради якої крок і є;
    - `не вдалося постукати в Traefik на 127.0.0.1:443` — Traefik лежить або
      не слухає 443.

13. **«Зовнішня перевірка https»** — очікується
    `https://<домен>/ → 200 (редіректів: 1)`. Крок іде за редіректами (`-L`)
    і приймає **рівно 2xx як кінцевий код**: `/` віддає 307 на `/login`, а вже
    той відповідає 200. Раніше тут приймалося будь-яке `3??` на першій же
    відповіді — це зеленило деплой на редірект-петлі, яку дає режим
    Cloudflare SSL = Flexible (розділ 2.9); тепер такий випадок червоний.
    Якщо `DOMAIN` у `PROD_ENV` не заданий або дорівнює `localhost`, крок
    друкує `::warning::` і чесно пропускається — прогін лишається зеленим.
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

- [ ] **Справжній Let's Encrypt від Traefik, а не локальний CA.**

  > 🔴 **Публічний `curl` на домені тут НЕ доказ — і не буде ним ніколи, поки
  > стоїть помаранчева хмара.** Домен за проксі Cloudflare (розділ 2.9), тобто
  > TLS-з'єднання аж два: браузер↔CF і CF↔origin. Публічний `curl` бачить
  > **сертифікат Cloudflare**, а не той, що випустив Traefik, — навіть коли
  > Traefik усе випустив ідеально. Перевірка issuer на публічному URL дає
  > стабільно неправильну відповідь, тому нижче її замінено на дві, що
  > справді дивляться в origin.
  >
  > Як виглядає сертифікат CF (виміряно на цьому домені):
  >
  > ```
  > issuer=C=US, O=Let's Encrypt, CN=YE2
  > subject=CN=spread-monitor.xyz
  > X509v3 Subject Alternative Name: DNS:*.spread-monitor.xyz, DNS:spread-monitor.xyz
  > ```
  >
  > Він теж від Let's Encrypt — тому «issuer=Let's Encrypt» саме по собі
  > нічого не доводить. Відрізняє його **ім'я**: це wildcard на apex-домен
  > (`*.spread-monitor.xyz`), тобто Universal SSL, який CF бере собі сам.
  > Traefik із резолвером `le` видав би сертифікат рівно на
  > `ad-monitor.spread-monitor.xyz`, без wildcard-SAN.

  **Спосіб 1 — постукати в origin повз CF.** Потрібен справжній IP VPS
  (`dig` його вже не покаже — він віддає anycast-адреси CF; бери в панелі
  хостера):

  ```bash
  curl -sSI --resolve "ad-monitor.spread-monitor.xyz:443:<IP_VPS>" \
    https://ad-monitor.spread-monitor.xyz/
  ```

  У відповіді **не має бути** ні `server: cloudflare`, ні `cf-ray` — інакше
  ти все ще говориш з краєм CF, а не з origin. Сам сертифікат origin:

  ```bash
  openssl s_client -connect <IP_VPS>:443 \
    -servername ad-monitor.spread-monitor.xyz </dev/null 2>/dev/null \
    | openssl x509 -noout -issuer -subject -dates
  ```

  Очікується `issuer=... O=Let's Encrypt ...` **і**
  `subject=CN=ad-monitor.spread-monitor.xyz` — саме конкретний хост, не
  wildcard. `notAfter` — приблизно за 90 днів. Якщо issuer — `TRAEFIK
  DEFAULT CERT` або самопідписаний, ACME не відпрацював: дивись спосіб 2 і
  розділ 2.9 (тип челенджу).

  **Спосіб 2 — із самого VPS.** Traefik — процес на хості, поза бандлом
  деплою і поза правами користувача `deploy`, тому дивитись треба під root
  (або sudo), не через `docker compose` бандла olx-monitor:

  ```bash
  ssh root@<IP_VPS> "docker logs traefik 2>&1 | grep -i 'certificate\|acme' | tail -20"
  ```

  Шукай `certificate obtained successfully` і поруч
  `acme-v02.api.letsencrypt.org` — продовий сервер Let's Encrypt, а не
  `acme-staging-v02` (staging видає недовірений сертифікат) і не локальний CA.

  Сховище сертифікатів — `acme.json` у Traefik. Файл має права `600` і
  читається **лише root**, тому команда саме під root і без `cat` цілком (там
  лежить приватний ключ акаунта ACME):

  ```bash
  ssh root@<IP_VPS> "grep -o '\"main\":\"[^\"]*\"' /root/traefik/acme.json | sort -u"
  ```

  У списку має бути `ad-monitor.spread-monitor.xyz`. Порожній вивід або
  відсутність домену = Traefik сертифікат для нього так і не отримав.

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

- [ ] **А на самому VPS — рівно два біндинги, обидва на loopback.**

      ```bash
      sudo ss -ltnp | grep -E ':8010|:3030'
      ```

      Очікується два рядки, обидва з `127.0.0.1:` — жодного `0.0.0.0:` і
      жодного `*:`. Якщо там `0.0.0.0` — на сервері Compose старіший за
      2.24.4 і `!override` не спрацював (розділ 2.1); це не косметика, а
      відкритий у інтернет `api`/`web` повз Traefik і повз TLS.

      > ⚠️ Перевіряти треба саме `8010`/`3030`. `ss -ltnp | grep -E
      > ':8000|:3000'` **на VPS не покаже нічого і при повністю здоровому
      > стеку**: `8000` і `3000` — порти всередині контейнерів, на хост вони
      > виходять під іншими номерами (розділ 2.6).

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
- [ ] **Сайт справді відкривається, а не крутиться в редіректах.** Перевіряти
      треба саме з `-L`, бо один редірект тут штатний, а петля (розділ 2.9)
      на голому `curl -I` виглядає точно так само, як здоровий 307:

      ```bash
      curl -sS -o /dev/null -L --max-redirs 5 \
        -w 'final=%{http_code} url=%{url_effective} redirects=%{num_redirects}\n' \
        https://ad-monitor.spread-monitor.xyz/
      ```

      Очікується `final=200 url=https://ad-monitor.spread-monitor.xyz/login?next=%2F
      redirects=1`. `502`/`521`/`522` — origin не відповідає (розділ 5);
      `Maximum (5) redirects followed` — режим SSL у CF = Flexible (розділ 2.9).

## 5. Діагностика

| Симптом | Ймовірна причина | Що зробити |
| --- | --- | --- |
| Деплой червоний на кроці `prod-migrate` | Помилка в новій міграції, або база недоступна | `ssh` на сервер → `make prod-logs s=migrate`, перевір `docker compose ... ps postgres` |
| `prod-pull` не може дістати образ (401/403/`manifest unknown`) | `GHCR_PULL_TOKEN` протух/без `read:packages`, або образ не збудувався (перевір джобу `build` в Actions) | Перевипусти PAT з правильним скоупом; перевір, що `build` у GitHub Actions дійсно зелена й запушила тег |
| **404 від Traefik на домені** | Роутер `ad-monitor` не піднявся: файл не скопійований у `/root/traefik/dynamic/`, або `entryPoints`/`certResolver` в ньому не збігаються зі static-конфігом Traefik — тоді він мовчки ігнорує роутер, без помилки в лог (розділ 2.8) | Перевір, що `/root/traefik/dynamic/ad-monitor.yml` існує і збігається з `deploy/traefik/ad-monitor.yml` у репо; звір `entryPoints`/`certResolver` із `/root/traefik/traefik.yml`; `docker logs traefik` |
| **502 від Traefik** | Роутер живий, але бекенд (`web`, `127.0.0.1:3030`) не слухає — контейнер не піднявся або впав healthcheck-ланцюжок | `ss -ltnp \| grep -E ':3030\|:8010'` на самому VPS — має бути обидва; якщо немає, `make prod-logs s=web`, `make prod-ps` — шукай контейнер не в `Up` |
| **Сертифікат від local CA замість Let's Encrypt** | `DOMAIN` у `PROD_ENV` порожній/дорівнює `localhost`, або ACME-запит Traefik провалився (DNS ще не розійшовся, чи вичерпаний тижневий ліміт LE) і лишився старий/самопідписаний сертифікат | Перевіряти **на origin, не публічним curl** (розділ 4.2): `openssl s_client -connect <IP_VPS>:443 -servername домен </dev/null 2>/dev/null \| openssl x509 -noout -issuer -subject`; `docker logs traefik` на предмет помилок ACME; якщо ліміт — почекати тиждень |
| **`ERR_TOO_MANY_REDIRECTS` у браузері / нескінченний редірект** | Режим SSL/TLS у Cloudflare = **Flexible**: CF ходить в origin по http, Traefik редіректить на https, CF знову йде по http (розділ 2.9) | Підтвердити: `curl -sS -o /dev/null -L --max-redirs 5 -w '%{num_redirects}\n' https://домен/` → `Maximum (5) redirects followed`. Полагодити: CF → SSL/TLS → Overview → **Full (strict)** |
| **CF віддає `502`/`521`/`522` на домені** (у заголовках є `server: cloudflare` і `cf-ray`) | Це відповідь **краю CF**, а не origin: CF не достукався до VPS. Або Traefik лежить, або роут `ad-monitor` не зареєстрований, або `web` не слухає `127.0.0.1:3030` | На VPS по черзі: `docker ps \| grep traefik` (живий?), `ls -l /root/traefik/dynamic/ad-monitor.yml` (роут на місці?), `ss -ltnp \| grep :3030` (бекенд слухає?), `make prod-ps`. `521`/`522` майже завжди = origin не відповідає взагалі, `502` = відповів, але зламано |
| **Публічний `curl` показує сертифікат Cloudflare** (`subject=CN=spread-monitor.xyz`, SAN `*.spread-monitor.xyz`) | **Не дефект.** Так і має бути за помаранчевої хмари: браузер бачить Universal SSL краю CF, а не сертифікат Traefik (розділ 2.9) | Нічого не «лагодити». Дивитись сертифікат origin — `--resolve`/`openssl s_client` на IP VPS або `acme.json` на сервері, розділ 4.2 |
| **Сертифікат Traefik так і не випустився** (в `acme.json` домену немає, в логах ACME-помилки) | Тип ACME-челенджу несумісний із проксі CF. 🔴 `tlsChallenge` за помаранчевою хмарою не спрацює **ніколи**; `httpChallenge` ламає «Always Use HTTPS» у CF | Спершу з'ясувати тип: `grep -A8 -i certificatesresolvers /root/traefik/traefik.yml`, `docker logs traefik \| grep -i acme`. Далі — за матрицею й розвилкою в розділі 2.9. **Не перезапускати наосліп:** 5 невдалих валідацій на годину — і домен у rate limit |
| **Домен (і всі інші сайти VPS) перестали відкриватися після bootstrap/`ufw enable`**, при цьому контейнери живі й `ss -ltnp` показує зайняті 80/443 | ufw увімкнули з єдиним дозволеним `22/tcp`. Traefik у `network_mode: host` фільтрується ланцюгом `INPUT`, тобто ufw його ріже (розділ 2.6) | `sudo ufw status verbose` — у списку мають бути `80/tcp`, `443/tcp`, `443/udp`. Немає: `sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp`. SSH при цьому працює й нічого не підказує — саме тому симптом виглядає як «зламався Traefik» |
| **`ss -ltnp` на VPS показує `0.0.0.0:8000`/`0.0.0.0:3000`** (api і web видно з інтернету повз Traefik) | На сервері Compose `2.24.0`–`2.24.3`: тег `!override` там ще не підтримується, і списки `ports:` **мовчки зливаються** з базовим файлом (розділ 2.1) | `docker compose version --short` → якщо < `2.24.4`, онови `docker-compose-plugin` за розділом 2.1 і зроби `make prod-up`. Свіжий деплой цього більше не пропустить: крок «Перевірити оточення VPS» вимагає `2.24.4` |
| **`::warning::origin віддав 307, але без заголовків`** у деплої | На сервері лежить «гола» версія роуту без middleware'ів (або файл узагалі не оновлювали з часів мінімального роуту). Сайт працює, але без HSTS, nosniff, `X-Frame-Options`, `Referrer-Policy` | Перезалити `deploy/traefik/ad-monitor.yml` у `/root/traefik/dynamic/ad-monitor.yml` (розділ 2.8). Traefik підхопить сам, без рестарту |
| `ss -ltnp \| grep ':8000\|:3000'` на VPS порожній | **Не дефект.** Це порти всередині контейнерів; на хості вони `8010`/`3030` (розділ 2.6) | Дивитись `ss -ltnp \| grep -E ':8010\|:3030'` — там і мають бути два рядки на `127.0.0.1` |
| Стара версія Compose — оверлей не читається | На сервері оновили ОС, але не плагін Compose | Крок «Перевірити оточення VPS» у `deploy.yml` ловить це заздалегідь і валить деплой з поясненням — онови за розділом 2.1 |
| Один із сервісів olx-monitor у циклі рестартів | Найчастіше — відсутня/невалідна змінна в `PROD_ENV`, або нестача пам'яті (розділ нижче про celery) | `make prod-logs s=<сервіс>` |
| Деплой червоний на `▸ celery`: `celery не піднявся за ~2 хв` або `celery у циклі рестартів` | Або новий образ не стартує (помилка імпорту, невалідна змінна), або на сервері закінчилась пам'ять і воркера вбиває OOM | Крок сам друкує `logs --tail=50` обох сервісів — дивись їх першими; далі `docker stats`, `dmesg \| grep -i oom`. Сайт при цьому працює, тому симптом ззовні непомітний: не «фільтри не опитуються», а тиша |
| `bot` у `Exited (0)`, і це турбує | Порожній `TELEGRAM_BOT_TOKEN` — штатний стан, деплой на нього не червоніє навмисно | Додай токен у `PROD_ENV` і зроби пуш (або `workflow_dispatch`) — на наступному деплої `bot` підніметься |
| **`::error::Віддалений скрипт деплою завершився з кодом 0, але НЕ добіг до кінця`** | Якась команда у віддаленому скрипті прочитала **stdin** і з'їла його хвіст. Скрипт іде на сервер через `bash -s`, тобто сам лежить у stdin; команда, що його читає (класика — `docker compose run` без `-T`/`</dev/null`), забирає решту тексту собі, bash дочитує до EOF і чесно виходить із нулем. Історичний випадок: `prod-migrate` проковтнув `up`, `health` і перевірку celery — деплой зазеленів, застосувавши **лише міграції** | Подивись у логу, на якому `▸` обірвався вивід: винна команда — рівно та, що під ним. Полагодь у **`Makefile`** (додай `</dev/null` у відповідну ціль), а не в `deploy.yml` — тоді захищений і ручний запуск із сервера. Стан сервера після такої помилки викоченим НЕ вважається: перевір `make prod-ps` і доклади `make prod-up` руками |
| **`::error::Запущені контейнери НЕ на задеплоєному тегу <SHA>`** | Команди деплою відпрацювали, але контейнери лишились від попереднього коміта: Compose не побачив змін, `.env` не переписався, або `up -d` упав на одному сервісі. **Найнебезпечніший стан** — міграції вже застосовані, а код старий | Крок друкує, які саме сервіси й на якому образі. На сервері: `cat .env \| grep IMAGE_TAG` (чи той SHA?), `make prod-ps`, далі `make prod-pull && make prod-up`. Якщо нова міграція несумісна зі старим кодом — сайт до цього моменту вже може віддавати помилки, тому це терміново |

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
make prod-health              # /health в API і сторінка web, по loopback (8010/3030)
make prod-down                 # зупинити стек (дані в томах лишаються)
```

> ℹ️ **Каталог `docker/` у `~/olx-monitor` на сервері — сміття від старих
> деплоїв, не поломка.** Бандл розкладається `tar -xzf`, а він нічого не
> видаляє: якщо до переїзду на Traefik туди їхав `docker/Caddyfile`, він так і
> лежить. На роботу це не впливає ніяк — прод-оверлей знімає `build:` тегом
> `!reset`, тому `docker/Dockerfile.*` ніхто не читає, а мертвий контейнер
> `caddy` прибирає `--remove-orphans` у `make prod-up`. Перевірено: підкладений
> `docker/Caddyfile` не змінив нічого в ланцюзі `pull → migrate → up → health`.
> Прибрати можна руками, одноразово: `rm -rf ~/olx-monitor/docker`.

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

Твердження про Cloudflare (розділ 2.9) виміряні ззовні на живому домені
2026-08-16, а не взяті зі стелі:

```
$ dig +short A ad-monitor.spread-monitor.xyz
188.114.97.10          ← anycast Cloudflare, не IP VPS (октети плавають
188.114.96.10             між замірами — це нормально)

$ curl -sSI https://ad-monitor.spread-monitor.xyz/ | grep -iE 'server:|cf-ray:'
server: cloudflare
cf-ray: a2c10a4b9bc625c0-VIE

$ curl -sS -o /dev/null -L --max-redirs 5 -w '%{http_code} %{num_redirects}\n' \
    https://ad-monitor.spread-monitor.xyz/
200 1                  ← петлі немає, тобто режим CF = Full або Full (strict)

$ echo | openssl s_client -connect ad-monitor.spread-monitor.xyz:443 \
    -servername ad-monitor.spread-monitor.xyz 2>/dev/null \
    | openssl x509 -noout -issuer -subject -ext subjectAltName
issuer=C=US, O=Let's Encrypt, CN=YE2
subject=CN=spread-monitor.xyz
X509v3 Subject Alternative Name: DNS:*.spread-monitor.xyz, DNS:spread-monitor.xyz
                       ← wildcard на apex = Universal SSL краю CF, не сертифікат Traefik

$ curl -sS -o /dev/null -w '%{http_code} %{redirect_url}\n' \
    'http://ad-monitor.spread-monitor.xyz/.well-known/acme-challenge/probe'
404                    ← без редіректу: HTTP-01 дійшов би до origin
```

Те, що виміряти ззовні **не можна**, у документі й не стверджується:
фактичний режим SSL у панелі CF (видно лише за симптомами), тип ACME-челенджу
в static-конфігу Traefik і вміст `acme.json` — для них дані рівно команди
перевірки й розвилка, а не готова відповідь.

Нову логіку кроку «Зовнішня перевірка https» прогнано на трьох сценаріях:
живий прод (`200`, 1 редірект → зелено), локальний сервер-петля
(`301` при `num_redirects=5`, curl виходить з кодом 47 → червоно) і мертвий
origin (`000` → червоно). Стара логіка на сценарії-петлі давала **зелено** —
саме цю діру й закрито.

### Заміри хвилі рев'ю (2026-08-16)

**Файрвол (розділ 2.6)** — відтворено, а не виведено з міркувань. Контейнер
`debian:12` (`--privileged`, порт 80 опублікований назовні), усередині —
`python3 -m http.server 80` як імітація Traefik у `network_mode: host`:

```
ДО    ufw inactive                     → curl ззовні: HTTP 200
ПІСЛЯ старий скрипт (лише 22/tcp)      → curl: (28) timeout, HTTP 000
ПІСЛЯ виправлений скрипт (22 + 80/443) → curl ззовні: HTTP 200
```

`ufw status` після старого скрипта показував рівно два рядки (`22/tcp` і
`22/tcp (v6)`) при `DEFAULT_INPUT_POLICY="DROP"` у `/etc/default/ufw`.
Гілку «ufw уже активний» перевірено окремо: з відкритими 80/443 скрипт мовчить,
без них — друкує попередження й нічого не змінює.

**Підлога Compose (розділ 2.1)** — бісекція на офіційних бінарниках
`docker/compose` v2.24.0…v2.24.6, той самий репозиторний оверлей. Перехід
рівно між `2.24.3` і `2.24.4`; на 2.24.0–2.24.3 `stderr` порожній, тобто
попередження про невідомий тег немає. Джоба `compose-config`, запущена проти
Compose 2.24.0, червоніє з текстом «порт видно з інтернету повз Traefik і повз
TLS» — тобто гейт правий, підлога була ні.

Заразом перевірено те, що під підозрою було саме через нестандартність:
**`x-prod-domain: ${DOMAIN:?…}` на 2.24.0 працює** — інтерполяція
`x-`-ключів на верхньому рівні є, і без `DOMAIN` `config` виходить із кодом 15
і рівно тим текстом, що в оверлеї. На 2.24.4+ `config` не друкує жодного
попередження, `!reset` знімає `build:` з усіх сервісів.

**Ланцюг деплою** — прогнаний повністю, на тимчасовому каталозі й локальному
`registry:2` замість GHCR: збірка бандла (рівно 4 файли, `IMAGE_*` із
`PROD_ENV` викинуті й дописані свої) → розгортання `tar -xzf` → `pull` →
`migrate` → `up` → `prod-health` (`200`/`200`) → перевірка celery → `ps`.
Повторний прогін того самого коміта — теж зелений (ідемпотентність).
Підкладений у каталог деплою `docker/Caddyfile` (успадкований стан від
можливих старих деплоїв) не зламав нічого.

**Роут Traefik** — файл `deploy/traefik/ad-monitor.yml` згодований справжньому
`traefik:v3` (file-провайдер, `certResolver: le` з навмисно недосяжним ACME
caserver, щоб не витратити жодної спроби Let's Encrypt). Traefik прийняв його
без зауважень у лозі, і origin віддав рівно ті чотири заголовки, що описані в
розділі 2.8. Новий крок деплою перевірений на всіх чотирьох станах: роут із
middleware'ами (зелено), «голий» роут (попередження зі списком відсутніх
заголовків), файл роуту відсутній (`404`), Traefik зупинений (не достукались).

**Лінтери:** `actionlint` — чисто; `scripts/bootstrap-vps.sh` — `bash -n` і
`shellcheck --severity=warning` без зауважень; усі 16 фрагментів `run:` із
`deploy.yml`, **включно з тілами всіх трьох лапкованих heredoc-ів**, витягнуті
й прогнані через `bash -n` і `shellcheck --severity=style` — без зауважень.

Чесно: доступу до самого VPS і до панелі Cloudflare під рукою не було, тому
розділи 2–4 у частині, що стосується сервера (кроки на `ssh root@`, вміст
`/root/traefik/`, `acme.json`), — це перевірена логіка й синтаксично
коректні команди, а не прогнаний наживо сценарій. Усе, що можна було
зміряти ззовні, зміряно й наведено вище.
