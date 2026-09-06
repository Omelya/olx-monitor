/**
 * Виключні слова у формі фільтра: розбір поля і межі.
 *
 * Перевіряються рівно ті правила, які **повторюють бекенд**
 * (`apps/api/app/schemas/filter.py::_validate_exclude_words`). Розходження тут
 * ламається тихо: форма показала б людині один список, а зберігся б інший.
 *
 * Окремо зафіксовано, що роздільник — **тільки перенос рядка**. Спокуса
 * додати кому виглядає нешкідливою рівно доти, доки фразу з комою не почне
 * різати навпіл кожне збереження — фільтр змінювався б сам, без участі людини.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  filterFormSchema,
  formatExcludeWords,
  MAX_EXCLUDE_WORDS,
  parseExcludeWords,
  type FilterFormInput,
} from "@/lib/validation/filter";

/** Заповнена форма — щоб у кожному тесті було видно лише те, що перевіряється. */
function formValues(overrides: Partial<FilterFormInput> = {}): FilterFormInput {
  return {
    name: "iPhone 15",
    query: "iphone 15",
    exclude_words: "",
    category_id: "",
    region_id: "",
    city_id: "",
    district_id: "",
    distance: "",
    price_from: "",
    price_to: "",
    price_drop_min_percent: "",
    price_drop_min_amount: "",
    listing_max_age_days: "",
    currency: "",
    state: [],
    owner_type: "",
    check_interval_seconds: "300",
    is_active: true,
    extras: {},
    ...overrides,
  };
}

function errorFor(input: FilterFormInput, path: string): string | undefined {
  const parsed = filterFormSchema.safeParse(input);
  if (parsed.success) {
    return undefined;
  }
  return parsed.error.issues.find((issue) => issue.path.join(".") === path)?.message;
}

function parsedWords(input: FilterFormInput): string[] {
  const parsed = filterFormSchema.safeParse(input);
  assert.ok(parsed.success, "форма мала пройти валідацію");
  return parsed.data.exclude_words;
}

describe("розбір поля", () => {
  test("одне слово на рядок", () => {
    assert.deepEqual(parseExcludeWords("на запчастини\nрозбитий"), ["на запчастини", "розбитий"]);
  });

  test("порожні рядки й пробіли по краях зникають", () => {
    assert.deepEqual(parseExcludeWords("\n  розбитий  \n\n   \n"), ["розбитий"]);
  });

  test("регістр зводиться, повтори прибираються", () => {
    assert.deepEqual(parseExcludeWords("Розбитий\nРОЗБИТИЙ\nрозбитий"), ["розбитий"]);
  });

  test("подвійні пробіли всередині фрази згортаються", () => {
    assert.deepEqual(parseExcludeWords("на    запчастини"), ["на запчастини"]);
  });

  test("кома роздільником не є — інакше фраза з комою різалася б надвоє", () => {
    assert.deepEqual(parseExcludeWords("розбір, не на ходу"), ["розбір, не на ходу"]);
  });

  test("порожнє поле — порожній список, а не список із порожнього рядка", () => {
    assert.deepEqual(parseExcludeWords(""), []);
  });
});

describe("зворотний бік", () => {
  test("список із бекенду й назад дає той самий список", () => {
    const words = ["на запчастини", "розбитий"];

    assert.deepEqual(parseExcludeWords(formatExcludeWords(words)), words);
  });

  test("фільтр без виключних слів дає порожнє поле", () => {
    assert.equal(formatExcludeWords(undefined), "");
    assert.equal(formatExcludeWords([]), "");
  });
});

describe("межі", () => {
  test("список їде в API вже розібраним", () => {
    assert.deepEqual(parsedWords(formValues({ exclude_words: "Розбитий\n\nна запчастини" })), [
      "розбитий",
      "на запчастини",
    ]);
  });

  test("забагато слів — помилка під самим полем", () => {
    const many = Array.from({ length: MAX_EXCLUDE_WORDS + 1 }, (_, index) => `слово${index}`);

    assert.match(
      errorFor(formValues({ exclude_words: many.join("\n") }), "exclude_words") ?? "",
      /Забагато виключних слів/,
    );
  });

  test("рівно межа — ще можна", () => {
    const many = Array.from({ length: MAX_EXCLUDE_WORDS }, (_, index) => `слово${index}`);

    assert.equal(parsedWords(formValues({ exclude_words: many.join("\n") })).length, 50);
  });

  test("задовге слово — помилка під полем", () => {
    assert.match(
      errorFor(formValues({ exclude_words: "я".repeat(51) }), "exclude_words") ?? "",
      /задовге/,
    );
  });

  test("слово з самих розділових знаків ні з чим не збіжиться", () => {
    assert.match(
      errorFor(formValues({ exclude_words: "!!!" }), "exclude_words") ?? "",
      /не містить жодної літери чи цифри/,
    );
  });

  test("виключні слова не рятують фільтр без звуження", () => {
    // Те саме правило, що на бекенді: мінус-слова не звужують запит до OLX —
    // вони лише відкидають частину вже отриманої видачі.
    assert.match(
      errorFor(formValues({ query: "", exclude_words: "розбитий" }), "query") ?? "",
      /Заповніть хоча б пошуковий запит/,
    );
  });
});
