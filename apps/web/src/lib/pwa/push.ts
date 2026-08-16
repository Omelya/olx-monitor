/**
 * Все, що про push знає **браузер**: чи він його взагалі вміє, чи є вже
 * підписка і як її завести.
 *
 * Модуль клієнтський від першого рядка — тут `navigator`, `window` і
 * `Notification`, тож викликати його можна лише з `"use client"`-компонентів і
 * лише після монтування.
 *
 * Розмову з нашим API він не веде: підписку в базу кладе Server Action
 * (`lib/channels/actions.ts`). Межа проходить рівно тут, щоб компонент картки
 * не змішував дві різні відмови — «браузер не дав дозволу» і «сервер не
 * зберіг».
 */

import type { WebPushSubscriptionCreate } from "@/lib/api/types";

/**
 * Чому push недоступний. Три причини, і поводитися з ними треба по-різному:
 *
 * * `ios-not-installed` — **найважливіша**. На iPhone і iPad Safari віддає
 *   push лише застосунку, який додали на екран «Додому». У вкладці кнопка
 *   «увімкнути» не зробить нічого, тож замість неї має бути інструкція;
 * * `insecure` — сторінка не по HTTPS. `localhost` — виняток за
 *   специфікацією, тож локально цього не побачити, а на VPS без сертифіката —
 *   тільки це й видно (див. README, «Розгортання»);
 * * `unsupported` — браузер без Push API взагалі.
 */
export type PushUnsupportedReason = "ios-not-installed" | "insecure" | "unsupported";

export type PushSupport = { supported: true } | { supported: false; reason: PushUnsupportedReason };

/** Чи запущені ми як встановлений застосунок, а не як вкладка. */
export function isStandalone(): boolean {
  return (
    window.matchMedia("(display-mode: standalone)").matches ||
    // Safari на iOS не підтримує `display-mode` — там свій нестандартний прапорець.
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  );
}

/** iPhone, iPod або iPad. iPadOS 13+ представляється як Macintosh — ловимо за тачем. */
export function isIos(): boolean {
  const ua = navigator.userAgent;
  return /iP(hone|od|ad)/.test(ua) || (ua.includes("Macintosh") && navigator.maxTouchPoints > 1);
}

export function checkPushSupport(): PushSupport {
  // Порядок перевірок — від найзмістовнішої причини до найзагальнішої. На
  // невстановленій iOS-PWA `PushManager` теж відсутній, і якби ми питали про
  // нього першим, людина отримала б «браузер не підтримує» замість «додайте
  // на екран Додому» — тобто неправду.
  if (isIos() && !isStandalone()) {
    return { supported: false, reason: "ios-not-installed" };
  }
  if (!window.isSecureContext) {
    return { supported: false, reason: "insecure" };
  }
  if (
    !("serviceWorker" in navigator) ||
    !("PushManager" in window) ||
    !("Notification" in window)
  ) {
    return { supported: false, reason: "unsupported" };
  }
  return { supported: true };
}

/** Поточний дозвіл на сповіщення. `denied` — це назавжди, доки людина не змінить його в налаштуваннях. */
export function permissionState(): NotificationPermission {
  return Notification.permission;
}

/**
 * Endpoint підписки цього браузера — або `null`, якщо її немає.
 *
 * Саме endpoint, а не сам об'єкт: назовні з модуля потрібен лише ідентифікатор,
 * за яким картка впізнає свій канал серед інших пристроїв людини.
 */
export async function readSubscriptionEndpoint(): Promise<string | null> {
  const registration = await navigator.serviceWorker.getRegistration();
  const subscription = await registration?.pushManager.getSubscription();
  return subscription?.endpoint ?? null;
}

/**
 * Спитати дозвіл. `granted` — можна підписуватися, решта — ні.
 *
 * Викликається **тільки** з обробника кліку: браузери показують запит лише у
 * відповідь на дію людини, а «тихий» виклик частина з них одразу відхиляє й
 * запам'ятовує це як відмову.
 */
export function requestPermission(): Promise<NotificationPermission> {
  return Notification.requestPermission();
}

/**
 * Підписка цього браузера, готова до відправки на сервер.
 *
 * `fresh: true` — викинути наявну підписку й завести нову. Потрібно рівно в
 * одному випадку: підписка протухла, сервер отримав 410 і вимкнув канал —
 * перепідписувати той самий мертвий endpoint було б безглуздо.
 *
 * Наявна підписка з **іншим** `applicationServerKey` теж викидається, і не
 * заради охайності: `subscribe()` із новим ключем поверх старої підписки кидає
 * `InvalidStateError`, і кнопка просто перестала б працювати.
 */
export async function ensureSubscription(
  publicKey: string,
  { fresh = false }: { fresh?: boolean } = {},
): Promise<WebPushSubscriptionCreate> {
  const applicationServerKey = decodeKey(publicKey);
  // `register()` перед `ready` — на випадок, коли людина натиснула кнопку
  // раніше, ніж SW зареєструвався сам (`RegisterServiceWorker` чекає `load`).
  // Виклик ідемпотентний: другого воркера з цього не з'явиться.
  await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  const registration = await navigator.serviceWorker.ready;

  let subscription = await registration.pushManager.getSubscription();
  if (subscription && (fresh || !hasKey(subscription, applicationServerKey))) {
    await subscription.unsubscribe();
    subscription = null;
  }
  subscription ??= await registration.pushManager.subscribe({
    // Обов'язково `true`: браузер вимагає обіцянки, що кожен push стане
    // видимим сповіщенням, і мовчазні push просто не доставляє.
    userVisibleOnly: true,
    applicationServerKey,
  });

  return toPayload(subscription);
}

/**
 * Прибрати підписку з браузера. Повертає endpoint, який щойно перестав діяти.
 *
 * Порядок «спершу сервер, потім браузер» лишається на совісті виклику: якщо
 * зняти підписку тут, а запит до API не пройде, у базі залишиться канал, у
 * який уже нічим не достукатися.
 */
export async function dropSubscription(): Promise<string | null> {
  const registration = await navigator.serviceWorker.getRegistration();
  const subscription = await registration?.pushManager.getSubscription();
  if (!subscription) {
    return null;
  }
  const { endpoint } = subscription;
  await subscription.unsubscribe();
  return endpoint;
}

/**
 * Куди саме йде push — назва сервісу за доменом endpoint'а.
 *
 * Точнішого джерела немає: підписка не каже, з якого браузера вона, а
 * `endpoint` вказує на push-сервіс вендора. Для списку «мої пристрої» цього
 * достатньо, щоб відрізнити телефон від ноутбука.
 */
export function describeEndpoint(endpoint: string | null | undefined): string {
  if (!endpoint) {
    return "Невідомий браузер";
  }
  let host: string;
  try {
    host = new URL(endpoint).hostname;
  } catch {
    return "Невідомий браузер";
  }
  if (host.endsWith("googleapis.com")) {
    return "Chrome, Edge або інший браузер на Chromium";
  }
  if (host.endsWith("mozilla.com")) {
    return "Firefox";
  }
  if (host.endsWith("push.apple.com")) {
    return "Safari";
  }
  if (host.endsWith("notify.windows.com")) {
    return "Windows";
  }
  return host;
}

// ────────────────────────────── внутрішнє ──────────────────────────────

/** `PushSubscription` → тіло запиту. Поля беруться поіменно, а не `toJSON()`. */
function toPayload(subscription: PushSubscription): WebPushSubscriptionCreate {
  const { endpoint, keys } = subscription.toJSON();
  const p256dh = keys?.p256dh;
  const auth = keys?.auth;
  if (!endpoint || !p256dh || !auth) {
    throw new Error("Браузер віддав підписку без ключів шифрування");
  }
  return { endpoint, keys: { p256dh, auth } };
}

/**
 * base64url → байти: `applicationServerKey` приймає саме їх.
 *
 * Ключ приїжджає з API у base64url без padding-у (так його бачить і решта
 * екосистеми web-push), а `atob` розуміє тільки класичний base64 з `=`.
 */
function decodeKey(publicKey: string): ArrayBuffer {
  const base64 = publicKey.replace(/-/g, "+").replace(/_/g, "/");
  const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), "=");
  const binary = atob(padded);
  // `ArrayBuffer`, а не `Uint8Array`: обидва підходять `applicationServerKey`,
  // але лише в буфера тип не залежить від того, як TypeScript цього тижня
  // параметризує типовані масиви (`Uint8Array<ArrayBufferLike>`).
  const buffer = new ArrayBuffer(binary.length);
  const bytes = new Uint8Array(buffer);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return buffer;
}

/** Чи підписана ця підписка нашим поточним ключем VAPID. */
function hasKey(subscription: PushSubscription, expected: ArrayBuffer): boolean {
  const actual = subscription.options.applicationServerKey;
  if (!actual) {
    // Браузер не показує ключ (так поводиться частина версій Safari) —
    // вважаємо, що збігається: зайва перепідписка тут гірша за її відсутність,
    // бо змінює endpoint і плодить мертві канали.
    return true;
  }
  const bytes = new Uint8Array(actual);
  const wanted = new Uint8Array(expected);
  return bytes.length === wanted.length && bytes.every((byte, index) => byte === wanted[index]);
}
