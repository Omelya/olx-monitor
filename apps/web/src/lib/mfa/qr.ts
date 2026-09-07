/**
 * Кодувальник QR — рівно стільки, скільки треба для `otpauth://`-URI.
 *
 * 🔴 **Чому свій, а не бібліотека.** Бекенд віддає рядок і навмисно не малює
 * картинку (див. `MfaSetupRead`), тож малювати мусить фронтенд. Готових
 * пакетів вистачає, але образ фронтенду ставить залежності з
 * `--frozen-lockfile`, тобто кожна нова коштує лок-файлу й перезбірки, а
 * найпопулярніші кодувальники тягнуть за собою або canvas, або власний шар
 * роботи з файлами — заради єдиного рядка, який ми кодуємо. Тут же задача
 * вужча за загальний QR настільки, що вміщається в один файл: вхід завжди
 * ASCII (URI), режим завжди байтовий, а розмір підбирається під довжину.
 *
 * ⚠️ **Свідомо неповна реалізація.** Підтримано лише те, що потрібно:
 * байтовий режим, версії 1–10, рівень корекції M. Кандзі, числовий і
 * альфанумерний режими не реалізовані — вони дали б коротший код, але
 * `otpauth://`-URI містить малі літери й `:`, тобто в альфанумерний не
 * влазить у принципі. Рядок, довший за місткість версії 10 (213 байтів на
 * рівні M), — це вже не наш випадок: найдовший реальний URI цього сервісу
 * коротший за 150 байт.
 *
 * 🔴 **Сітка модулів — плоскі `Uint8Array`, а не масив масивів**, і це не
 * мікрооптимізація. У проєкті увімкнено `noUncheckedIndexedAccess`, тобто
 * `matrix[y][x]` має тип `number | undefined` і кожне звернення до сітки
 * вимагало б або перевірки, або `!`. У типізованому масиві індекс дає
 * `number` — код лишається без жодного `!` там, де індексів найбільше і де
 * зайвий `!` найлегше поставити на справжню помилку.
 *
 * Перевіряється тест-вектором зі стандарту й повним обертом «закодували →
 * розкодували» (`test/mfa-qr.test.ts`): кодувальник, який «майже працює», дав
 * би картинку, яку камера не читає, а очима таку помилку не побачити.
 */

/**
 * Місткість у байтах для версій 1–10 на рівні корекції M.
 *
 * Числа зі стандарту (ISO/IEC 18004, таблиця 7). Тримати їх таблицею, а не
 * рахувати з блоків, простіше й чесніше: підбір версії — це єдине місце, де
 * вони потрібні.
 */
const BYTE_CAPACITY_M = [0, 14, 26, 42, 62, 84, 106, 122, 152, 180, 213];

/**
 * Розкладка блоків рівня M за версіями: скільки кодових слів корекції на блок
 * і як діляться дані.
 *
 * Поля замість кортежу — щоб `[a, b, c, d, e]` не довелося пам'ятати напам'ять
 * у трьох місцях, і щоб `noUncheckedIndexedAccess` не перетворював
 * деструктуризацію на `| undefined`.
 */
interface BlockLayout {
  /** Кодових слів корекції на кожен блок. */
  ecPerBlock: number;
  group1Blocks: number;
  group1Size: number;
  group2Blocks: number;
  group2Size: number;
}

const EC_TABLE_M: readonly BlockLayout[] = [
  { ecPerBlock: 0, group1Blocks: 0, group1Size: 0, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 10, group1Blocks: 1, group1Size: 16, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 16, group1Blocks: 1, group1Size: 28, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 26, group1Blocks: 1, group1Size: 44, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 18, group1Blocks: 2, group1Size: 32, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 24, group1Blocks: 2, group1Size: 43, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 16, group1Blocks: 4, group1Size: 27, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 18, group1Blocks: 4, group1Size: 31, group2Blocks: 0, group2Size: 0 },
  { ecPerBlock: 22, group1Blocks: 2, group1Size: 38, group2Blocks: 2, group2Size: 39 },
  { ecPerBlock: 22, group1Blocks: 3, group1Size: 36, group2Blocks: 2, group2Size: 37 },
  { ecPerBlock: 26, group1Blocks: 4, group1Size: 43, group2Blocks: 1, group2Size: 44 },
];

/** Координати центрів шаблонів вирівнювання за версіями 1–10. */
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

/** Найбільша версія, яку вміє цей модуль. */
const MAX_VERSION = 10;

// ─────────────────────── Арифметика поля GF(256) ───────────────────────
// Таблиці логарифмів будуються один раз на модуль: множення в полі — це
// найгарячіший цикл кодування, і робити його через зсуви щоразу немає сенсу.

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);

{
  let x = 1;
  for (let i = 0; i < 255; i += 1) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) {
      // Породжувальний многочлен QR — 0x11d.
      x ^= 0x11d;
    }
  }
  for (let i = 255; i < 512; i += 1) {
    GF_EXP[i] = byteAt(GF_EXP, i - 255);
  }
}

/**
 * Байт із типізованого масиву як `number`.
 *
 * ⚠️ Існує рівно через `noUncheckedIndexedAccess`: під ним `Uint8Array[i]` має
 * тип `number | undefined`, хоч за межами масиву тут не буває жодного
 * звернення — усі індекси нижче обчислюються з довжин самих масивів. Нуль у
 * запасному варіанті недосяжний, і саме тому він нуль, а не виняток: кидати
 * помилку в коді, який її ніколи не кине, означало б удавати перевірку, якої
 * насправді немає. Альтернатива — `!` на кожному зверненні, а їх тут десятки,
 * і серед них легко загубився б `!` на справжній помилці.
 */
function byteAt(bytes: Uint8Array, index: number): number {
  return bytes[index] ?? 0;
}

function gfMultiply(a: number, b: number): number {
  if (a === 0 || b === 0) {
    return 0;
  }
  return byteAt(GF_EXP, byteAt(GF_LOG, a) + byteAt(GF_LOG, b));
}

/** Породжувальний многочлен для `count` кодових слів корекції. */
function generatorPolynomial(count: number): Uint8Array {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < count; i += 1) {
    const next = new Uint8Array(poly.length + 1);
    for (let j = 0; j < poly.length; j += 1) {
      next[j] = byteAt(next, j) ^ byteAt(poly, j);
      next[j + 1] = byteAt(next, j + 1) ^ gfMultiply(byteAt(poly, j), byteAt(GF_EXP, i));
    }
    poly = next;
  }
  return poly;
}

/** Кодові слова корекції Ріда — Соломона для одного блоку даних. */
function errorCorrectionCodewords(data: Uint8Array, count: number): Uint8Array {
  const generator = generatorPolynomial(count);
  const remainder = new Uint8Array(data.length + count);
  remainder.set(data);

  for (let i = 0; i < data.length; i += 1) {
    const factor = byteAt(remainder, i);
    if (factor === 0) {
      continue;
    }
    for (let j = 0; j < generator.length; j += 1) {
      remainder[i + j] = byteAt(remainder, i + j) ^ gfMultiply(byteAt(generator, j), factor);
    }
  }
  return remainder.slice(data.length);
}

// ─────────────────────────── Потік бітів ───────────────────────────────

/**
 * Кодові слова даних: режим, довжина, самі байти, термінатор і заповнювачі.
 *
 * Заповнювачі 0xec / 0x11 чергуються — так вимагає стандарт; вони добивають
 * блок до повної місткості версії, коли рядок коротший за неї.
 */
function buildDataCodewords(bytes: Uint8Array, version: number, total: number): Uint8Array {
  const bits: number[] = [];
  const push = (value: number, length: number): void => {
    for (let i = length - 1; i >= 0; i -= 1) {
      bits.push((value >>> i) & 1);
    }
  };

  // Байтовий режим — 0b0100.
  push(0b0100, 4);
  push(bytes.length, version <= 9 ? 8 : 16);
  for (const byte of bytes) {
    push(byte, 8);
  }

  // Термінатор — до чотирьох нулів, але не далі за місткість.
  const capacityBits = total * 8;
  for (let i = 0; i < 4 && bits.length < capacityBits; i += 1) {
    bits.push(0);
  }
  while (bits.length % 8 !== 0) {
    bits.push(0);
  }

  const codewords = new Uint8Array(total);
  const filled = bits.length / 8;
  for (let i = 0; i < filled; i += 1) {
    let byte = 0;
    for (let j = 0; j < 8; j += 1) {
      byte = (byte << 1) | (bits[i * 8 + j] ?? 0);
    }
    codewords[i] = byte;
  }
  for (let i = filled; i < total; i += 1) {
    codewords[i] = (i - filled) % 2 === 0 ? 0xec : 0x11;
  }
  return codewords;
}

/** Найменша версія, у яку влазить рядок. `null` — не влазить нікуди. */
function pickVersion(byteLength: number): number | null {
  for (let version = 1; version <= MAX_VERSION; version += 1) {
    if (byteLength <= (BYTE_CAPACITY_M[version] ?? 0)) {
      return version;
    }
  }
  return null;
}

/** Розкладка блоків цієї версії. */
function layoutOf(version: number): BlockLayout {
  const layout = EC_TABLE_M[version];
  if (!layout) {
    throw new Error(`Немає розкладки блоків для версії ${version}`);
  }
  return layout;
}

/** Скільки всього кодових слів даних вміщає версія на рівні M. */
function dataCodewords(layout: BlockLayout): number {
  return layout.group1Blocks * layout.group1Size + layout.group2Blocks * layout.group2Size;
}

/**
 * Перемежувати блоки даних і корекції так, як вимагає стандарт.
 *
 * Саме тут ховається помилка, яку найлегше зробити й найважче побачити: від
 * версії 5 блоків більше одного, і кодові слова йдуть не підряд, а по колу —
 * спершу перші байти всіх блоків, потім другі, і так далі. Зібраний «підряд»
 * код виглядає бездоганно і не читається жодною камерою.
 */
function interleave(data: Uint8Array, layout: BlockLayout): Uint8Array {
  const blocks: Uint8Array[] = [];
  let offset = 0;
  for (let i = 0; i < layout.group1Blocks; i += 1) {
    blocks.push(data.slice(offset, offset + layout.group1Size));
    offset += layout.group1Size;
  }
  for (let i = 0; i < layout.group2Blocks; i += 1) {
    blocks.push(data.slice(offset, offset + layout.group2Size));
    offset += layout.group2Size;
  }

  const ecBlocks = blocks.map((block) => errorCorrectionCodewords(block, layout.ecPerBlock));

  const result: number[] = [];
  const maxData = Math.max(...blocks.map((block) => block.length));
  for (let i = 0; i < maxData; i += 1) {
    for (const block of blocks) {
      if (i < block.length) {
        result.push(byteAt(block, i));
      }
    }
  }
  for (let i = 0; i < layout.ecPerBlock; i += 1) {
    for (const block of ecBlocks) {
      result.push(byteAt(block, i));
    }
  }
  return new Uint8Array(result);
}

// ─────────────────────────── Матриця ───────────────────────────────────

/**
 * Сітка модулів у плоскому вигляді.
 *
 * `modules` — сам код (1 — чорний), `reserved` — службові зони, у які не можна
 * писати дані: шаблони пошуку, синхронізації, вирівнювання й смуги під
 * службові біти. Обидві однакового розміру `size × size`.
 */
class Grid {
  readonly size: number;
  private readonly modules: Uint8Array;
  private readonly reservedCells: Uint8Array;

  constructor(size: number) {
    this.size = size;
    this.modules = new Uint8Array(size * size);
    this.reservedCells = new Uint8Array(size * size);
  }

  private index(row: number, column: number): number {
    return row * this.size + column;
  }

  inside(row: number, column: number): boolean {
    return row >= 0 && row < this.size && column >= 0 && column < this.size;
  }

  get(row: number, column: number): boolean {
    return this.modules[this.index(row, column)] === 1;
  }

  set(row: number, column: number, black: boolean): void {
    this.modules[this.index(row, column)] = black ? 1 : 0;
  }

  isReserved(row: number, column: number): boolean {
    return this.reservedCells[this.index(row, column)] === 1;
  }

  reserve(row: number, column: number): void {
    this.reservedCells[this.index(row, column)] = 1;
  }

  /** Копія модулів — щоб приміряти маску, не псуючи оригінал. */
  cloneModules(): Uint8Array {
    return this.modules.slice();
  }
}

function placeFinder(grid: Grid, row: number, column: number): void {
  for (let r = -1; r <= 7; r += 1) {
    for (let c = -1; c <= 7; c += 1) {
      const y = row + r;
      const x = column + c;
      if (!grid.inside(y, x)) {
        continue;
      }
      const onBorder = r === 0 || r === 6 || c === 0 || c === 6;
      const inCenter = r >= 2 && r <= 4 && c >= 2 && c <= 4;
      grid.set(y, x, onBorder || inCenter);
      grid.reserve(y, x);
    }
  }
}

function placeAlignment(grid: Grid, version: number): void {
  const centers = ALIGNMENT_CENTERS[version] ?? [];
  for (const row of centers) {
    for (const column of centers) {
      // Кути, зайняті шаблонами пошуку, пропускаємо.
      if (grid.isReserved(row, column)) {
        continue;
      }
      for (let r = -2; r <= 2; r += 1) {
        for (let c = -2; c <= 2; c += 1) {
          grid.set(row + r, column + c, Math.max(Math.abs(r), Math.abs(c)) !== 1);
          grid.reserve(row + r, column + c);
        }
      }
    }
  }
}

function placeTimingAndReserved(grid: Grid): void {
  const last = grid.size - 1;

  for (let i = 8; i < grid.size - 8; i += 1) {
    const black = i % 2 === 0;
    grid.set(6, i, black);
    grid.reserve(6, i);
    grid.set(i, 6, black);
    grid.reserve(i, 6);
  }

  // Темний модуль — завжди чорний і завжди на цьому місці.
  grid.set(grid.size - 8, 8, true);
  grid.reserve(grid.size - 8, 8);

  // Смуги під службову інформацію (формат) біля кожного шаблону пошуку.
  for (let i = 0; i <= 8; i += 1) {
    if (i !== 6) {
      grid.reserve(8, i);
      grid.reserve(i, 8);
    }
  }
  for (let i = 0; i < 8; i += 1) {
    grid.reserve(8, last - i);
    grid.reserve(last - i, 8);
  }
}

/**
 * Розкласти кодові слова по сітці «змійкою» знизу вгору, по два стовпці.
 *
 * Стовпець 6 пропускається цілком — там вертикальний шаблон синхронізації.
 */
function placeCodewords(grid: Grid, codewords: Uint8Array): void {
  let bitIndex = 0;
  let upward = true;

  for (let right = grid.size - 1; right >= 1; right -= 2) {
    if (right === 6) {
      right = 5;
    }
    for (let step = 0; step < grid.size; step += 1) {
      const y = upward ? grid.size - 1 - step : step;
      for (const x of [right, right - 1]) {
        if (grid.isReserved(y, x)) {
          continue;
        }
        const byte = codewords[bitIndex >>> 3] ?? 0;
        grid.set(y, x, ((byte >>> (7 - (bitIndex & 7))) & 1) === 1);
        bitIndex += 1;
      }
    }
    upward = !upward;
  }
}

/** Вісім масок стандарту — умова «інвертувати модуль (row, column)». */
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

/**
 * Службові біти формату: рівень корекції плюс номер маски, з власною
 * корекцією BCH і фіксованою маскою 0x5412.
 *
 * Рівень M кодується як `0b00` — саме тому в коді немає окремої константи
 * рівня: вона дорівнює нулю й нічого не додала б, крім множення на нуль.
 */
function formatBits(mask: number): number {
  const data = mask;
  let bch = data << 10;
  for (let i = 4; i >= 0; i -= 1) {
    if (bch & (1 << (i + 10))) {
      bch ^= 0x537 << i;
    }
  }
  return ((data << 10) | bch) ^ 0x5412;
}

/** Плоска сітка після маски: службові біти формату лягають поверх. */
function withMask(grid: Grid, mask: number): Uint8Array {
  const test = MASKS[mask];
  if (!test) {
    throw new Error(`Немає маски ${mask}`);
  }

  const size = grid.size;
  const masked = grid.cloneModules();
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      if (grid.isReserved(y, x)) {
        continue;
      }
      const flipped = grid.get(y, x) !== test(y, x);
      masked[y * size + x] = flipped ? 1 : 0;
    }
  }

  const bits = formatBits(mask);
  for (let i = 0; i < 15; i += 1) {
    const black = ((bits >>> i) & 1) === 1 ? 1 : 0;
    // Копія біля лівого верхнього шаблону.
    if (i < 6) {
      masked[8 * size + i] = black;
    } else if (i < 8) {
      masked[8 * size + i + 1] = black;
    } else if (i === 8) {
      masked[7 * size + 8] = black;
    } else {
      masked[(14 - i) * size + 8] = black;
    }
    // Друга копія — розірвана між двома іншими кутами: сім бітів угору по
    // стовпцю 8 від нижнього краю і вісім управо по рядку 8 від правого.
    //
    // 🔴 Саме **сім**, а не вісім. Восьмий модуль знизу — це `(size - 8, 8)`,
    // тобто той самий «темний модуль», який стандарт вимагає тримати чорним
    // завжди. Затерти його службовим бітом легко (межа зсунута рівно на
    // одиницю), і код при цьому лишається схожим на правильний — але камери
    // впираються саме в цей модуль, бо він для них ознака «це QR, а не
    // випадковий візерунок». Тримає межу тест
    // (`test/mfa-qr.test.ts`, «темний модуль на місці»).
    if (i < 7) {
      masked[(size - 1 - i) * size + 8] = black;
    } else {
      masked[8 * size + size - 15 + i] = black;
    }
  }
  return masked;
}

/**
 * Штраф за читабельність (правила 1–4 стандарту).
 *
 * Потрібен, щоб обрати маску: стандарт вимагає перебрати всі вісім і взяти ту,
 * що дає найменший штраф. Пропустити цей крок означало б інколи видавати код,
 * який камера читає з третього разу, — а виглядав би він при цьому нормально.
 */
function penalty(cells: Uint8Array, size: number): number {
  const at = (row: number, column: number): number => byteAt(cells, row * size + column);
  let score = 0;

  // Правило 1: п'ять і більше однакових модулів поспіль — у рядках і стовпцях.
  for (let i = 0; i < size; i += 1) {
    for (const horizontal of [true, false]) {
      let run = 1;
      for (let j = 1; j < size; j += 1) {
        const current = horizontal ? at(i, j) : at(j, i);
        const previous = horizontal ? at(i, j - 1) : at(j - 1, i);
        if (current === previous) {
          run += 1;
          continue;
        }
        if (run >= 5) {
          score += run - 2;
        }
        run = 1;
      }
      if (run >= 5) {
        score += run - 2;
      }
    }
  }

  // Правило 2: однотонні квадрати 2×2.
  for (let y = 0; y < size - 1; y += 1) {
    for (let x = 0; x < size - 1; x += 1) {
      const value = at(y, x);
      if (at(y, x + 1) === value && at(y + 1, x) === value && at(y + 1, x + 1) === value) {
        score += 3;
      }
    }
  }

  // Правило 3: візерунок 1:1:3:1:1 із тихою зоною — той, що камера плутає з
  // шаблоном пошуку.
  const pattern = [1, 0, 1, 1, 1, 0, 1];
  for (let i = 0; i < size; i += 1) {
    for (let j = 0; j + 7 <= size; j += 1) {
      for (const horizontal of [true, false]) {
        const cell = (offset: number): number =>
          horizontal ? at(i, j + offset) : at(j + offset, i);

        if (!pattern.every((value, k) => cell(k) === value)) {
          continue;
        }
        const quietBefore = j >= 4 && [1, 2, 3, 4].every((back) => cell(-back) === 0);
        const quietAfter = j + 11 <= size && [7, 8, 9, 10].every((ahead) => cell(ahead) === 0);
        if (quietBefore || quietAfter) {
          score += 40;
        }
      }
    }
  }

  // Правило 4: перекіс балансу чорного й білого.
  let dark = 0;
  for (const value of cells) {
    dark += value;
  }
  const percent = (dark * 100) / (size * size);
  score += Math.floor(Math.abs(percent - 50) / 5) * 10;

  return score;
}

/**
 * Рядок → матриця модулів QR (`true` — чорний), рядками зверху вниз.
 *
 * @throws Error якщо рядок не влазить у версію 10 — далі цей модуль не вміє, і
 *   мовчки віддати нечитабельний код було б гірше за відмову.
 */
export function encodeQr(value: string): boolean[][] {
  const bytes = new TextEncoder().encode(value);
  const version = pickVersion(bytes.length);
  if (version === null) {
    throw new Error(`Рядок задовгий для QR версії ${MAX_VERSION}: ${bytes.length} байтів`);
  }

  const layout = layoutOf(version);
  const codewords = interleave(buildDataCodewords(bytes, version, dataCodewords(layout)), layout);

  const size = version * 4 + 17;
  const grid = new Grid(size);
  placeFinder(grid, 0, 0);
  placeFinder(grid, 0, size - 7);
  placeFinder(grid, size - 7, 0);
  placeAlignment(grid, version);
  placeTimingAndReserved(grid);
  placeCodewords(grid, codewords);

  // Маска обирається перебором — так вимагає стандарт (див. `penalty`).
  let best = withMask(grid, 0);
  let bestScore = penalty(best, size);
  for (let mask = 1; mask < MASKS.length; mask += 1) {
    const candidate = withMask(grid, mask);
    const score = penalty(candidate, size);
    if (score < bestScore) {
      bestScore = score;
      best = candidate;
    }
  }

  return Array.from({ length: size }, (_row, y) =>
    Array.from({ length: size }, (_column, x) => best[y * size + x] === 1),
  );
}

/**
 * Матриця → `<path d="…">` для SVG.
 *
 * Один `path` на весь код, а не квадратик на модуль: у версії 10 модулів
 * майже чотири тисячі, і стільки елементів у DOM браузер малює помітно
 * довше, ніж одну команду.
 */
export function qrPathData(modules: readonly (readonly boolean[])[]): string {
  const parts: string[] = [];
  for (let y = 0; y < modules.length; y += 1) {
    const row = modules[y] ?? [];
    for (let x = 0; x < row.length; x += 1) {
      if (row[x]) {
        parts.push(`M${x} ${y}h1v1h-1z`);
      }
    }
  }
  return parts.join("");
}

/**
 * Ширина «тихої зони» в модулях.
 *
 * Чотири модулі — мінімум зі стандарту. Без неї камера часто не знаходить код
 * взагалі, а на око картинка виглядає цілком нормально.
 */
export const QR_QUIET_ZONE = 4;
