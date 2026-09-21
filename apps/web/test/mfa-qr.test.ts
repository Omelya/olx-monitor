/**
 * Кодувальник QR (`lib/mfa/qr.ts`).
 *
 * 🔴 **Найдорожчий тест файлу — повний оберт «закодували → розкодували».**
 * Помилка в кодувальнику QR не виглядає як помилка: картинка виходить рівно
 * така сама на око — з трьома квадратами по кутах і візерунком усередині, — і
 * єдина ознака, що щось не так, це камера, яка нічого не бачить. Очима таку
 * поломку не ловлять узагалі, тож тут вона ловиться розбором самої матриці.
 *
 * Розкодувальник у цьому файлі — навмисно **незалежна** реалізація, а не
 * виклик внутрішніх функцій кодувальника: спільна помилка в спільному коді
 * дала б зелений тест на непрацюючому коді.
 *
 * Перевіряються три речі:
 *  1. структура (розмір, шаблони пошуку й синхронізації) — те, за чим камера
 *     взагалі знаходить код;
 *  2. службові біти формату — без них не читається нічого, навіть якщо дані
 *     розкладені бездоганно;
 *  3. самі дані, включно з версіями від 5, де блоків більше одного й кодові
 *     слова йдуть по колу (`interleave`) — найтихіша з можливих помилок.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { QR_QUIET_ZONE, encodeQr, qrPathData } from "@/lib/mfa/qr";

/** Справжній `otpauth://`-URI у тому вигляді, як його віддає бекенд. */
const OTPAUTH_URI =
  "otpauth://totp/%D0%97%D0%BD%D0%B0%D0%B9%D0%B4%D0%BE:me%40example.com" +
  "?secret=JBSWY3DPEHPK3PXP&issuer=%D0%97%D0%BD%D0%B0%D0%B9%D0%B4%D0%BE";

const MASKS: readonly ((row: number, column: number) => boolean)[] = [
  (r, c) => (r + c) % 2 === 0,
  (r) => r % 2 === 0,
  (_r, c) => c % 3 === 0,
  (r, c) => (r + c) % 3 === 0,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
  (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
  (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0,
  (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0,
];

const ALIGNMENT_CENTERS: readonly (readonly number[])[] = [
  [],
  [],
  [6, 18],
  [6, 22],
  [6, 26],
  [6, 30],
  [6, 34],
  [6, 22, 38],
  [6, 24, 42],
  [6, 26, 46],
  [6, 28, 50],
];

/** `[кодових слів корекції, блоків групи 1, даних у блоці, блоків групи 2, даних]`. */
const EC_TABLE_M: readonly (readonly number[])[] = [
  [0, 0, 0, 0, 0],
  [10, 1, 16, 0, 0],
  [16, 1, 28, 0, 0],
  [26, 1, 44, 0, 0],
  [18, 2, 32, 0, 0],
  [24, 2, 43, 0, 0],
  [16, 4, 27, 0, 0],
  [18, 4, 31, 0, 0],
  [22, 2, 38, 2, 39],
  [22, 3, 36, 2, 37],
  [26, 4, 43, 1, 44],
];

function at(modules: boolean[][], row: number, column: number): boolean {
  return modules[row]?.[column] ?? false;
}

/** Службові біти формату з першої копії: рівень корекції й номер маски. */
function readFormat(modules: boolean[][]): { ec: number; mask: number } {
  const bit = (row: number, column: number): number => (at(modules, row, column) ? 1 : 0);
  const sequence: number[] = [];
  for (let i = 0; i < 6; i += 1) {
    sequence.push(bit(8, i));
  }
  sequence.push(bit(8, 7), bit(8, 8), bit(7, 8));
  for (let i = 5; i >= 0; i -= 1) {
    sequence.push(bit(i, 8));
  }

  let bits = 0;
  sequence.forEach((value, index) => {
    bits |= value << index;
  });
  bits ^= 0x5412;
  return { ec: (bits >>> 13) & 0b11, mask: (bits >>> 10) & 0b111 };
}

/** Ті самі службові зони, що й у кодувальника, — але порахованi незалежно. */
function reservedCells(size: number, version: number): boolean[][] {
  const reserved = Array.from({ length: size }, () => new Array<boolean>(size).fill(false));
  const mark = (row: number, column: number): void => {
    if (row >= 0 && row < size && column >= 0 && column < size) {
      const line = reserved[row];
      if (line) {
        line[column] = true;
      }
    }
  };

  for (const [row, column] of [
    [0, 0],
    [0, size - 7],
    [size - 7, 0],
  ] as const) {
    for (let r = -1; r <= 7; r += 1) {
      for (let c = -1; c <= 7; c += 1) {
        mark(row + r, column + c);
      }
    }
  }
  for (let i = 8; i < size - 8; i += 1) {
    mark(6, i);
    mark(i, 6);
  }
  mark(size - 8, 8);
  for (let i = 0; i <= 8; i += 1) {
    if (i !== 6) {
      mark(8, i);
      mark(i, 8);
    }
  }
  for (let i = 0; i < 8; i += 1) {
    mark(8, size - 1 - i);
    mark(size - 1 - i, 8);
  }

  for (const row of ALIGNMENT_CENTERS[version] ?? []) {
    for (const column of ALIGNMENT_CENTERS[version] ?? []) {
      const nearFinder =
        (row <= 8 && column <= 8) ||
        (row <= 8 && column >= size - 9) ||
        (row >= size - 9 && column <= 8);
      if (nearFinder) {
        continue;
      }
      for (let r = -2; r <= 2; r += 1) {
        for (let c = -2; c <= 2; c += 1) {
          mark(row + r, column + c);
        }
      }
    }
  }
  return reserved;
}

/**
 * Незалежний розкодувальник: матриця → рядок.
 *
 * Читає рівно те, що читала б камера: знімає маску, збирає кодові слова
 * змійкою, розперемежовує блоки й розбирає байтовий режим.
 */
function decodeQr(modules: boolean[][]): string {
  const size = modules.length;
  const version = (size - 17) / 4;
  const { mask } = readFormat(modules);
  const test = MASKS[mask];
  assert.ok(test, `невідома маска ${mask}`);
  const reserved = reservedCells(size, version);

  const bits: number[] = [];
  let upward = true;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) {
      right = 5;
    }
    for (let step = 0; step < size; step += 1) {
      const y = upward ? size - 1 - step : step;
      for (const x of [right, right - 1]) {
        if (reserved[y]?.[x]) {
          continue;
        }
        const unmasked = at(modules, y, x) !== test(y, x);
        bits.push(unmasked ? 1 : 0);
      }
    }
    upward = !upward;
  }

  const codewords: number[] = [];
  for (let i = 0; i + 8 <= bits.length; i += 8) {
    let byte = 0;
    for (let j = 0; j < 8; j += 1) {
      byte = (byte << 1) | (bits[i + j] ?? 0);
    }
    codewords.push(byte);
  }

  const layout = EC_TABLE_M[version] ?? [];
  const group1Blocks = layout[1] ?? 0;
  const group1Size = layout[2] ?? 0;
  const group2Blocks = layout[3] ?? 0;
  const group2Size = layout[4] ?? 0;
  const blockSizes = [
    ...new Array<number>(group1Blocks).fill(group1Size),
    ...new Array<number>(group2Blocks).fill(group2Size),
  ];

  // Зворотне перемежування: кодові слова лежать по колу, а не блоками підряд.
  const blocks = blockSizes.map((length) => new Array<number>(length));
  let cursor = 0;
  const longest = Math.max(...blockSizes);
  for (let i = 0; i < longest; i += 1) {
    blockSizes.forEach((length, blockIndex) => {
      if (i < length) {
        const block = blocks[blockIndex];
        if (block) {
          block[i] = codewords[cursor] ?? 0;
        }
        cursor += 1;
      }
    });
  }

  const dataBits: number[] = [];
  for (const byte of blocks.flat()) {
    for (let j = 7; j >= 0; j -= 1) {
      dataBits.push((byte >> j) & 1);
    }
  }

  let cursorBit = 0;
  const take = (length: number): number => {
    let value = 0;
    for (let i = 0; i < length; i += 1) {
      value = (value << 1) | (dataBits[cursorBit] ?? 0);
      cursorBit += 1;
    }
    return value;
  };

  assert.equal(take(4), 0b0100, "очікували байтовий режим");
  const length = take(version <= 9 ? 8 : 16);
  const bytes = new Uint8Array(length);
  for (let i = 0; i < length; i += 1) {
    bytes[i] = take(8);
  }
  return new TextDecoder().decode(bytes);
}

describe("encodeQr", () => {
  test("🔴 закодоване читається назад — на всіх версіях, які ми вміємо", () => {
    // Довжини підібрані так, щоб зачепити всі три розкладки блоків: одну
    // (v1–v4), кілька однакових (v6) і дві групи різного розміру (v10).
    // Саме на другій і третій ховається помилка перемежування, від якої код
    // виглядає бездоганно й не читається нічим.
    for (const value of [
      "HELLO WORLD",
      "https://example.com",
      OTPAUTH_URI,
      "x".repeat(180),
      "Привіт, світе — не-ASCII теж має пережити UTF-8",
    ]) {
      assert.equal(decodeQr(encodeQr(value)), value, `не розкодувався: ${value.slice(0, 40)}`);
    }
  });

  test("розмір відповідає версії, і версія береться найменша можлива", () => {
    // 21 = версія 1: найкоротший рядок не має роздувати картинку.
    assert.equal(encodeQr("olx").length, 21);
    // `otpauth://`-URI цього сервісу — 49×49 (версія 8). Версія більша, ніж
    // здається з довжини назви: кирилиця в issuer їде в URI у відсотковому
    // кодуванні, тобто по дев'ять символів на літеру.
    assert.equal(encodeQr(OTPAUTH_URI).length, 49);
    // Матриця квадратна — інакше все подальше читання зсунулося б.
    const modules = encodeQr(OTPAUTH_URI);
    for (const row of modules) {
      assert.equal(row.length, modules.length);
    }
  });

  test("шаблони пошуку стоять у трьох кутах — за ними камера й знаходить код", () => {
    const modules = encodeQr(OTPAUTH_URI);
    const size = modules.length;
    for (const [row, column] of [
      [0, 0],
      [0, size - 7],
      [size - 7, 0],
    ] as const) {
      // Кут шаблону — чорний, кільце навколо центру — біле, центр — чорний.
      assert.equal(at(modules, row, column), true);
      assert.equal(at(modules, row + 1, column + 1), false);
      assert.equal(at(modules, row + 3, column + 3), true);
    }
    // Четвертий кут шаблону не має — інакше орієнтацію не визначити. Перевіряємо
    // саме відсутність *шаблону*, а не колір одного модуля: у правому нижньому
    // куті лежать звичайні дані, і там цілком законно буває чорне.
    const corner = [0, 1, 2, 3, 4, 5, 6].map((r) =>
      [0, 1, 2, 3, 4, 5, 6].map((c) => at(modules, size - 7 + r, size - 7 + c)),
    );
    const isFinder = corner.every((row, r) =>
      row.every((dark, c) => {
        const ring = Math.max(Math.abs(r - 3), Math.abs(c - 3));
        return dark === (ring !== 2);
      }),
    );
    assert.equal(isFinder, false);
  });

  test("шаблон синхронізації чергується — по ньому камера міряє крок сітки", () => {
    const modules = encodeQr(OTPAUTH_URI);
    for (let i = 8; i < modules.length - 8; i += 1) {
      assert.equal(at(modules, 6, i), i % 2 === 0, `рядок синхронізації, стовпець ${i}`);
      assert.equal(at(modules, i, 6), i % 2 === 0, `стовпець синхронізації, рядок ${i}`);
    }
  });

  test("службові біти формату кажуть рівень M і ту саму маску в обох копіях", () => {
    const modules = encodeQr(OTPAUTH_URI);
    const { ec, mask } = readFormat(modules);
    // Рівень M кодується як 0b00 — саме його обіцяє докстрінг модуля.
    assert.equal(ec, 0);
    assert.ok(mask >= 0 && mask < 8);

    // Друга копія формату має збігатися з першою: камера читає ту, яку видно.
    const size = modules.length;
    for (let i = 0; i < 15; i += 1) {
      const first =
        i < 6
          ? at(modules, 8, i)
          : i < 8
            ? at(modules, 8, i + 1)
            : i === 8
              ? at(modules, 7, 8)
              : at(modules, 14 - i, 8);
      // Сім бітів угору по стовпцю 8 і вісім управо по рядку 8. Саме сім:
      // восьмий знизу — це «темний модуль», який службовим бітом не
      // затирається (див. окремий тест нижче).
      const second = i < 7 ? at(modules, size - 1 - i, 8) : at(modules, 8, size - 15 + i);
      assert.equal(first, second, `копії формату розійшлися на біті ${i}`);
    }
  });

  test("темний модуль на місці — його вимагає стандарт", () => {
    const modules = encodeQr(OTPAUTH_URI);
    assert.equal(at(modules, modules.length - 8, 8), true);
  });

  test("задовгий рядок — помилка, а не мовчазна нечитабельна картинка", () => {
    // Місткість версії 10 на рівні M — 213 байтів.
    assert.doesNotThrow(() => encodeQr("a".repeat(213)));
    assert.throws(() => encodeQr("a".repeat(214)), /задовгий/);
  });
});

describe("qrPathData", () => {
  test("малює прямокутник на кожен чорний модуль і жодного на білий", () => {
    // Три чорні модулі з чотирьох — рівно три команди `M…z`.
    const path = qrPathData([
      [true, false],
      [true, true],
    ]);
    assert.equal(path.match(/M/g)?.length, 3);
    assert.ok(path.startsWith("M0 0h1v1h-1z"));
    // Другий рядок — це `y = 1`: переплутані осі дали б дзеркальний код.
    assert.ok(path.includes("M0 1h1v1h-1z"));
    assert.ok(path.includes("M1 1h1v1h-1z"));
  });

  test("порожня матриця — порожній шлях, а не «M»", () => {
    assert.equal(qrPathData([[false, false]]), "");
  });
});

describe("QR_QUIET_ZONE", () => {
  test("тиха зона — чотири модулі, як вимагає стандарт", () => {
    // Менше — і камера часто не знаходить код узагалі, хоч на око картинка
    // виглядає нормально.
    assert.equal(QR_QUIET_ZONE, 4);
  });
});
