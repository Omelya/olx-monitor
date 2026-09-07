import { createHmac } from "node:crypto";

/**
 * TOTP (RFC 6238) — рівно стільки, скільки треба тесту, щоб зіграти роль
 * застосунку-автентифікатора.
 *
 * **Без залежності** навмисно: весь алгоритм — це HMAC-SHA1 від номера
 * 30-секундного вікна плюс динамічне зрізання, а HMAC у Node вбудований. Нова
 * бібліотека в `devDependencies` заради двадцяти рядків коштувала б лок-файлу
 * й перезбірки образу e2e — і все одно робила б рівно це.
 *
 * ⚠️ Це **тестовий** код і межа безпеки він ніяка: секрет тут відомий, бо тест
 * сам його щойно отримав із `POST /me/mfa/setup`. Перевіряє він не
 * криптографію (її перевіряє pytest на бекенді), а те, що фронтенд доводить
 * людину від QR до входу з кодом.
 */

/** Крок TOTP у секундах — те саме число, що в бекенді й у застосунках. */
const STEP_SECONDS = 30;

/** Скільки цифр у коді. */
const DIGITS = 6;

/**
 * Base32 (RFC 4648, без вирівнювання) → байти.
 *
 * Саме в такому вигляді секрет віддає `POST /me/mfa/setup` і саме такий рядок
 * людина вводить в застосунок руками.
 */
function base32Decode(secret: string): Buffer {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  // Регістр і `=` не значать нічого: застосунки приймають секрет як завгодно.
  const cleaned = secret.replace(/=+$/, "").replace(/\s+/g, "").toUpperCase();

  let bits = 0;
  let value = 0;
  const bytes: number[] = [];

  for (const character of cleaned) {
    const index = alphabet.indexOf(character);
    if (index === -1) {
      throw new Error(`Не base32: символ «${character}» у секреті`);
    }
    value = (value << 5) | index;
    bits += 5;
    if (bits >= 8) {
      bytes.push((value >>> (bits - 8)) & 0xff);
      bits -= 8;
    }
  }
  return Buffer.from(bytes);
}

/**
 * Код TOTP для секрета на заданий момент.
 *
 * @param secret base32 з `POST /me/mfa/setup`
 * @param atMs момент часу; за замовчуванням — зараз
 */
export function totp(secret: string, atMs: number = Date.now()): string {
  const counter = Math.floor(atMs / 1000 / STEP_SECONDS);

  // Лічильник — 8 байтів big-endian. `BigInt`, бо номер вікна вже не влазить
  // у 32 біти, а тихе переповнення дало б правильний з вигляду, але не той код.
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(BigInt(counter));

  const digest = createHmac("sha1", base32Decode(secret)).update(message).digest();

  // Динамічне зрізання: молодші 4 біти останнього байта кажуть, звідки брати
  // чотири байти результату.
  const offset = digest[digest.length - 1]! & 0x0f;
  const binary =
    ((digest[offset]! & 0x7f) << 24) |
    ((digest[offset + 1]! & 0xff) << 16) |
    ((digest[offset + 2]! & 0xff) << 8) |
    (digest[offset + 3]! & 0xff);

  return String(binary % 10 ** DIGITS).padStart(DIGITS, "0");
}

/**
 * Код, **відмінний** від щойно використаного.
 *
 * 🔴 Потрібен через те, що код одноразовий: бекенд не приймає той самий код
 * двічі, навіть поки не минули його 30 секунд (див. `POST /auth/login/mfa`).
 * Тест, який підтвердив підключення кодом, а потім увійшов ним же, впав би —
 * і виглядало б це як поломка входу, хоч насправді спрацював би захист від
 * повторного використання.
 *
 * Замість `waitForTimeout` на півхвилини просто беремо код **наступного**
 * вікна: бекенд приймає розбіжність ±1 крок, тож код із майбутнього на 30
 * секунд він порахує своїм. Тест від цього не стає повільнішим на пів
 * хвилини — а саме цього хвилинного очікування в спеці й не має бути.
 */
export function nextTotp(secret: string, previous: string): string {
  for (let step = 1; step <= 2; step += 1) {
    const candidate = totp(secret, Date.now() + step * STEP_SECONDS * 1000);
    if (candidate !== previous) {
      return candidate;
    }
  }
  throw new Error("Не вдалося отримати код, відмінний від попереднього");
}

/** Секрет із `otpauth://`-URI — щоб перевірити, що фронтенд малює QR саме з нього. */
export function secretFromUri(uri: string): string {
  const secret = new URL(uri).searchParams.get("secret");
  if (!secret) {
    throw new Error(`У URI немає секрета: ${uri}`);
  }
  return secret;
}
