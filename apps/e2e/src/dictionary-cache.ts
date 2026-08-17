import net from "node:net";

/**
 * Підміна кешу довідників OLX у Redis — заради одного сценарію, який інакше не
 * відтворити.
 *
 * **Що саме відтворюємо.** «OLX прибрав значення, яке вже лежить у збереженому
 * фільтрі» (`FilterRead.warnings`, `reason: "value_gone"`). Дочекатися цього
 * по-справжньому означало б чекати, поки OLX перейменує тип опалення — тобто
 * ніколи. А от стан, з якого бекенд це виводить, лежить у нас: опис категорії
 * в Redis. Прибрали значення з кешу — і бекенд бачить рівно те, що побачив би
 * назавтра після зміни в OLX.
 *
 * Це не «тест обманює систему»: ключ і формат запису тут ті самі, що пише сам
 * `DictionaryService` (`app/services/dictionaries.py`), а перевіряється не
 * підміна, а те, як застосунок поводиться з таким довідником.
 *
 * **Чому свій клієнт, а не бібліотека.** Потрібні дві команди, `GET` і `SETEX`,
 * а RESP — протокол, який уміщається в цей файл. Тягнути заради нього залежність
 * в e2e (де їх навмисно чотири) не варто.
 */

const HOST = process.env.REDIS_HOST ?? "redis";
const PORT = Number(process.env.REDIS_PORT ?? 6379);

/** Той самий префікс, що в `app/services/dictionaries.py::cache_key`. */
const PREFIX = "dict:v1:";

/**
 * Скільки жити підміненому запису. Свідомо коротко: підміна стосується одного
 * тесту, і лишати її на тижневий TTL (як у застосунку) означало б, що
 * наступний прогін почнеться зі зламаним довідником.
 */
const TTL_SECONDS = 120;

/** Один опис фільтра категорії — рівно ті поля, які пише кеш. */
type CachedFilter = {
  name: string;
  values?: { value: string; label: string }[];
  [key: string]: unknown;
};

type CachedDictionary = { fetched_at: string; items: CachedFilter[] };

/** Одна команда до Redis: підключитися, спитати, розібрати відповідь, закритися. */
async function command(args: string[]): Promise<string | null> {
  // RESP-масив рядків — саме так Redis чекає команду від клієнта.
  const payload =
    `*${args.length}\r\n` + args.map((arg) => `$${Buffer.byteLength(arg)}\r\n${arg}\r\n`).join("");

  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ host: HOST, port: PORT });
    const chunks: Buffer[] = [];

    socket.setTimeout(10_000, () => socket.destroy(new Error("Redis не відповів за 10 с")));
    socket.on("error", reject);
    socket.on("connect", () => socket.write(payload));
    socket.on("data", (chunk) => {
      chunks.push(chunk);
      const buffer = Buffer.concat(chunks);
      const end = buffer.indexOf("\r\n");
      if (end === -1) {
        return; // навіть перший рядок ще не приїхав
      }
      const head = buffer.subarray(0, end).toString();
      const done = (value: string | null) => {
        socket.end();
        resolve(value);
      };

      switch (head[0]) {
        // `-ERR …` — помилка самого Redis. Мовчати про неї не можна: тест
        // впаде пізніше й геть не там, де справжня причина.
        case "-":
          socket.end();
          reject(new Error(`Redis: ${head.slice(1)}`));
          return;
        // `+OK` (SETEX) і `:0`/`:1` (DEL) — короткі однорядкові відповіді.
        case "+":
        case ":":
          done(head.slice(1));
          return;
        // `$<довжина>` — значення. `$-1` означає «ключа немає». Решта приїде
        // кількома шматками: довідник категорії — це десятки кілобайт, тож
        // чекаємо, поки не набереться заявлена довжина, і рахуємо її в
        // **байтах** — у JSON тут кирилиця, і символи з довжиною не збігаються.
        case "$": {
          const length = Number(head.slice(1));
          if (length === -1) {
            done(null);
            return;
          }
          const body = buffer.subarray(end + 2);
          if (body.length >= length) {
            done(body.subarray(0, length).toString());
          }
          return;
        }
        default:
          socket.end();
          reject(new Error(`Незрозуміла відповідь Redis: ${head}`));
      }
    });
  });
}

/**
 * Прибрати одне значення `select`/`multiselect` з кешованого довідника категорії.
 *
 * Повертає `true`, якщо значення там було. `false` означає, що довідник ще не
 * кешований або значення в ньому немає — і це привід звалити тест, а не мовчки
 * перевіряти порожнечу: сценарій «значення зникло» без зниклого значення
 * перевіряв би геть інше.
 */
export async function dropDictionaryValue(
  categoryId: number,
  filterName: string,
  value: string,
): Promise<boolean> {
  const key = `${PREFIX}category-filters:${categoryId}`;
  const raw = await command(["GET", key]);
  if (raw === null) {
    return false;
  }

  const document = JSON.parse(raw) as CachedDictionary;
  let dropped = false;
  for (const item of document.items) {
    if (item.name !== filterName || item.values === undefined) {
      continue;
    }
    const kept = item.values.filter((option) => option.value !== value);
    dropped = kept.length !== item.values.length;
    item.values = kept;
  }

  if (!dropped) {
    return false;
  }
  await command(["SETEX", key, String(TTL_SECONDS), JSON.stringify(document)]);
  return true;
}

/**
 * Викинути кешований довідник категорії — щоб наступний тест бачив справжній.
 *
 * Викликається в `afterEach`: підміна не має переживати тест, який її зробив.
 * Наступне звернення наповнить кеш заново зі снімка або з OLX.
 */
export async function resetDictionary(categoryId: number): Promise<void> {
  await command(["DEL", `${PREFIX}category-filters:${categoryId}`]);
}
