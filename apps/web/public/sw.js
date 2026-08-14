/**
 * Service worker: приймання push і мінімальний офлайн.
 *
 * ⚠️ Головне правило цього файлу — **він майже нічого не перехоплює**, і це
 * навмисно.
 *
 * Сесія тримається в httpOnly-куках, а `middleware.ts` **проактивно
 * перевипускає access-токен**: на кожній навігації він може підмінити пару
 * токенів заголовком `Set-Cookie`. Service worker, який віддав би сторінку з
 * кешу, обійшов би middleware цілком — людина отримала б HTML, відрендерений
 * зі старим токеном, а нової пари не отримала б узагалі. Виглядало б це як
 * «мене випадково розлогінює», і знайти причину було б важко.
 *
 * Тому:
 *
 * * **дані API не кешуються ніколи.** Список фільтрів і історія мають бути
 *   свіжими; застарілий кеш тут гірший за його відсутність — людина дивилася б
 *   на вчорашні знахідки й вважала, що сервіс мовчить;
 *
 * * **навігації йдуть у мережу завжди.** Кеш вступає в дію рівно тоді, коли
 *   мережі немає: замість помилки браузера показується наша сторінка
 *   `/offline`. Відповідь мережі в кеш при цьому не кладеться;
 *
 * * **решта запитів (статика, картинки, RSC) не перехоплюється взагалі** — без
 *   `respondWith()` браузер обробляє їх сам, зі своїм HTTP-кешем.
 *
 * Що лишається на совісті SW: показати сповіщення (`push`) і відкрити
 * потрібну сторінку по кліку (`notificationclick`) — те, чого без нього
 * зробити неможливо.
 */

// Змінюй разом із вмістом PRECACHE: стара версія кешу видаляється в `activate`.
const CACHE_VERSION = "olx-monitor-v1";
const OFFLINE_URL = "/offline";

/**
 * Оболонка офлайн-режиму: сторінка «немає зв'язку» та іконки, які на ній
 * використовуються. Свідомо три файли, а не «весь застосунок»: сторінки тут
 * серверні й персональні, і класти їх у кеш означало б показувати чужі дані
 * після зміни користувача на спільному пристрої.
 */
const PRECACHE = [OFFLINE_URL, "/icons/icon-192.png", "/icons/badge-96.png"];

self.addEventListener("install", (event) => {
  // `skipWaiting` — щоб виправлення в SW не чекало закриття всіх вкладок.
  event.waitUntil(
    caches
      .open(CACHE_VERSION)
      // Провалений precache НЕ валить установлення. Кеш потрібен лише для
      // офлайн-заглушки, а на кону — push: якщо мережа моргнула саме в цю
      // секунду, людина має лишитися зі сповіщеннями, а не без service
      // worker'а. Наступна версія SW спробує наповнити кеш заново.
      .then((cache) => cache.addAll(PRECACHE))
      .catch((error) => console.warn("[sw] офлайн-оболонку не вдалося закешувати", error))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== CACHE_VERSION).map((key) => caches.delete(key))),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;

  // Єдиний випадок, коли SW узагалі втручається: перехід на сторінку. Усе
  // інше — включно з /api/*, RSC-запитами і статикою — браузер робить сам.
  if (request.mode !== "navigate") {
    return;
  }

  event.respondWith(
    // Спершу мережа й тільки мережа: інакше middleware не побачить запиту й не
    // оновить токен. У кеш відповідь НЕ кладеться — вона персональна.
    fetch(request).catch(() => caches.match(OFFLINE_URL, { ignoreSearch: true })),
  );
});

/**
 * Push від сервера. Навантаження — компактний JSON (`app/webpush/messages.py`),
 * рівно в тих іменах, які очікує `showNotification`.
 *
 * Показати сповіщення **обов'язково**: браузери карають за «тихий» push —
 * Chrome сам малює «Цей сайт оновлено у фоні», а після кількох таких може
 * відкликати дозвіл. Тому навіть на порожньому чи битому навантаженні
 * показується запасний текст.
 */
self.addEventListener("push", (event) => {
  const payload = readPayload(event.data);
  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      icon: payload.icon ?? "/icons/icon-192.png",
      badge: payload.badge ?? "/icons/badge-96.png",
      image: payload.image,
      // Однакові `tag` склеюються: повторна доставка того самого оголошення не
      // засипає шторку, а `renotify: false` не дзвонить удруге.
      tag: payload.tag,
      renotify: false,
      // Клік має відкрити оголошення, тож саме сповіщення нічого не робить.
      data: { url: payload.url ?? "/filters" },
    }),
  );
});

function readPayload(data) {
  const fallback = {
    title: "OLX Monitor",
    body: "Є нові оголошення за вашими фільтрами.",
    url: "/filters",
  };
  if (!data) {
    return fallback;
  }
  try {
    const parsed = data.json();
    return typeof parsed?.title === "string" ? parsed : fallback;
  } catch {
    return fallback;
  }
}

/**
 * Клік по сповіщенню.
 *
 * Якщо застосунок уже відкритий — фокусуємо вкладку, а не плодимо нові:
 * інакше десяток сповіщень перетворився б на десяток вкладок. Посилання на
 * оголошення веде на OLX (інший origin), тож така вкладка все одно відкриється
 * окремо — `client.navigate()` туди не працює.
 */
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data?.url ?? "/filters", self.location.origin);

  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      if (target.origin === self.location.origin) {
        const open = clients.find((client) => new URL(client.url).origin === target.origin);
        if (open) {
          return open.focus().then((focused) => focused.navigate(target.href));
        }
      }
      return self.clients.openWindow(target.href);
    }),
  );
});
