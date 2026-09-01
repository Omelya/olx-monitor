/**
 * Яку валюту показує форма редагування біля вже заданого порога.
 *
 * Поріг зберігається в `target_currency` — валюті, що була в оголошенні, **коли
 * поріг задали**. Поточна валюта оголошення живе окремо, в `listing.currency`,
 * і збігається з нею рівно доти, доки продавець не перевиставив оголошення в
 * іншій валюті. Схема API говорить про це прямо: «якщо продавець перевиставить
 * оголошення в іншій валюті, поріг перестане бути порівнянним».
 *
 * Саме в цьому розходженні форма й брехала: підпис поля вона будувала з
 * `listing.currency`, а число в полі приходило з `target_price`, вираженого в
 * `target_currency`. Людина бачила «Цільова ціна, USD» над числом 20000, яке
 * насправді 20000 UAH, — і опис під полем додавав «у USD — валюті цього
 * оголошення». Картка стеження (`watch-card.tsx`) при цьому показувала той
 * самий поріг правильно, через `formatMoney(target_price, target_currency)`,
 * тож два екрани про одне число говорили різне.
 *
 * ⚠️ Порога ще нема (`target_currency === null`) — інша річ: тоді число вводять
 * уперше, і воно буде саме в поточній валюті оголошення. Тут `listing.currency`
 * не помилка, а єдина правильна відповідь, і тест це закріплює окремо.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { targetPriceCurrency } from "@/lib/watches/target-currency";

describe("targetPriceCurrency", () => {
  test("поріг заданий — валюта порога, а не поточна валюта оголошення", () => {
    // Продавець перевиставив оголошення в USD, поріг лишився в UAH.
    assert.equal(targetPriceCurrency({ targetCurrency: "UAH", listingCurrency: "USD" }), "UAH");
  });

  test("порога ще нема — поточна валюта оголошення", () => {
    // Поле порожнє, число вводитимуть уперше — і саме в тій валюті, що зараз.
    assert.equal(targetPriceCurrency({ targetCurrency: null, listingCurrency: "USD" }), "USD");
  });

  test("валюти збіглися — та сама відповідь у будь-якому разі", () => {
    assert.equal(targetPriceCurrency({ targetCurrency: "UAH", listingCurrency: "UAH" }), "UAH");
  });

  test("оголошення без валюти, але поріг заданий — валюта порога", () => {
    // `listing.currency` необов'язкове в схемі; поріг від цього не перестає
    // бути вираженим у своїй валюті.
    assert.equal(targetPriceCurrency({ targetCurrency: "UAH", listingCurrency: null }), "UAH");
  });

  test("нема нічого — нема й підпису", () => {
    // `NotifyFields` розрізняє це окремою гілкою: без валюти підпис не
    // вигадується, а стає просто «Цільова ціна».
    assert.equal(targetPriceCurrency({ targetCurrency: null, listingCurrency: null }), null);
    assert.equal(targetPriceCurrency({ targetCurrency: null, listingCurrency: undefined }), null);
  });
});
