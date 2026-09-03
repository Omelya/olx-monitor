/**
 * Схема адреси вебхука: що форма відсіює сама, а що лишає бекенду.
 *
 * Межа тут — головне, що перевіряється, і вона не косметична. Клієнт бачить
 * лише сам рядок; чи веде адреса у внутрішню мережу, знає тільки бекенд, бо
 * для цього треба спитати DNS (`app/webhook/url.py::assert_public_host`).
 *
 * 🔴 Тому схема мусить бути **суворою до форми й сліпою до змісту**:
 *
 * 1. Порожньо, не URL, не `https` — помилка ще у формі: відповідь API відома
 *    заздалегідь (`webhook_url_scheme` тощо), і йти по неї в мережу означало б
 *    показати помилку на секунду пізніше без жодної користі.
 * 2. `https://localhost/hook` схема **пропускає**, і це навмисно. Вона не має
 *    права вирішувати за DNS: сьогодні ім'я приватне, завтра ні. Відмову з
 *    кодом `webhook_url_private_host` віддає API, а форма показує її під полем.
 *    Схема, яка почала б це вгадувати, мовчки розійшлася б із бекендом.
 * 3. Фрагмент зрізається. `urlunsplit` на бекенді викидає його завжди, тож без
 *    цього поле показувало б одне, а в базу лягло б інше — і людина порівнювала
 *    б із приймачем адресу, якої не існує.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { webhookChannelSchema } from "@/lib/validation/channel";

/** Повідомлення про помилку поля — так само, як його читає форма. */
function errorFor(url: string): string | undefined {
  const parsed = webhookChannelSchema.safeParse({ url });
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === "url")?.message;
}

/** Нормалізоване значення, яке поїде в тіло запиту. */
function valueOf(url: string): string | undefined {
  const parsed = webhookChannelSchema.safeParse({ url });
  return parsed.success ? parsed.data.url : undefined;
}

describe("webhookChannelSchema: що приймається", () => {
  test("звичайна https-адреса з шляхом", () => {
    assert.equal(valueOf("https://example.com/hooks/olx"), "https://example.com/hooks/olx");
  });

  test("порт і рядок запиту зберігаються", () => {
    // Порт сам по собі нічого не забороняє — рішення ухвалює хост, і ухвалює
    // його бекенд. Форма не має права викидати частину адреси приймача.
    assert.equal(
      valueOf("https://example.com:8443/hook?src=olx"),
      "https://example.com:8443/hook?src=olx",
    );
  });

  test("пробіли по краях зрізаються", () => {
    assert.equal(valueOf("  https://example.com/hook  "), "https://example.com/hook");
  });

  test("приватний на вигляд хост схема пропускає — це відповідь API, а не форми", () => {
    // Див. п. 2 у шапці файлу: перевірка хоста вимагає DNS, якого в браузері
    // немає. Форма показує 422 `webhook_url_private_host` під полем.
    assert.equal(errorFor("https://localhost/hook"), undefined);
    assert.equal(errorFor("https://192.168.0.10/hook"), undefined);
  });
});

describe("webhookChannelSchema: що відсіюється до запиту", () => {
  test("порожнє поле", () => {
    assert.equal(errorFor(""), "Введіть адресу приймача");
    assert.equal(errorFor("   "), "Введіть адресу приймача");
  });

  test("не абсолютна адреса", () => {
    const expected = "Це не схоже на повну адресу — потрібен вигляд https://example.com/hook";
    assert.equal(errorFor("example.com/hook"), expected);
    assert.equal(errorFor("/hooks/olx"), expected);
    assert.equal(errorFor("щось геть не адреса"), expected);
  });

  test("http відхиляється: тіло підписане, але не зашифроване", () => {
    assert.equal(errorFor("http://example.com/hook"), "Адреса вебхука має починатися з https://");
  });

  test("чужа схема — теж помилка про https", () => {
    assert.equal(errorFor("ftp://example.com/hook"), "Адреса вебхука має починатися з https://");
  });

  test("нерозбірливий рядок дає рівно одну помилку, а не дві про одне", () => {
    // `isHttps` мовчить на тому, що вже позначив `isAbsoluteHttpUrl`: два
    // повідомлення під одним полем читаються як дві різні проблеми.
    const parsed = webhookChannelSchema.safeParse({ url: "не адреса" });
    assert.equal(parsed.success, false);
    assert.equal(parsed.success === false && parsed.error.issues.length, 1);
  });
});

describe("webhookChannelSchema: нормалізація", () => {
  test("фрагмент зрізається — бекенд його однаково викине", () => {
    assert.equal(valueOf("https://example.com/hook#section"), "https://example.com/hook");
  });

  test("порожній фрагмент теж не лишає решітки", () => {
    assert.equal(valueOf("https://example.com/hook#"), "https://example.com/hook");
  });

  test("решітка в рядку запиту не рятується — це той самий фрагмент", () => {
    // `?a=1#b` — фрагмент починається з `#`, що б не стояло перед ним.
    assert.equal(valueOf("https://example.com/hook?a=1#b"), "https://example.com/hook?a=1");
  });
});
