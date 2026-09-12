import { formatDateTimeFull, plural } from "@/lib/format";
import type {
  RegistryAction,
  VehicleAttributes,
  VehicleOperGroup,
  VehicleReportRead,
  VehicleReportStatus,
  WantedVerdict,
} from "@/lib/api/types";

/**
 * Звіт про авто в рядки для людини — і жодного слова більше, ніж витримують дані.
 *
 * ## Чому текст збирається тут, а не в JSX
 *
 * З тієї ж причини, що й у `lib/listings/benchmark.ts`: складання речення —
 * це логіка, і вона мусить бути під тестом. Юніт-тести тут ходять через
 * `node --test` і React не піднімають (`test/resolve-alias.mjs`), тож усе, що
 * можна перевірити, живе в чистому модулі. Компонент
 * (`components/history/vehicle-report.tsx`) лишається розкладкою.
 *
 * ## 🔴 Чому блок не зникає при `no_vin` і `not_found`
 *
 * Дослівно та сама засада, що в `price-benchmark.tsx`, розділ «Чому блок не
 * зникає при `unknown`»: мовчазне зникнення читалося б як «із авто все
 * гаразд». Тут воно навіть гостріше, ніж із ціною, бо порожній стан — це
 * **головний** стан: VIN є лише у 29,3 % оголошень про авто, з них валідних
 * 87,4 %, з них у реєстрі 78,9 % — тобто хоч один запис має приблизно кожне
 * п'яте. Чотири з п'яти людей побачать саме «даних немає», і це має бути
 * названа відповідь, а не дірка в розкладці.
 *
 * ## 🔴 Чого тут не буде ніколи
 *
 * **Слова «чисте» під `not_found`.** `not_found` означає рівно одне: після
 * 2021 року авто не перереєстровували. Це не «перевірку пройдено», не
 * «записів немає в природі» і не «проблем немає» — реєстр МВС просто веде дії
 * з 2021 року. Формулювання взяте з контракту
 * (`apps/api/app/schemas/vehicle_report.py`), а не переказане своїми словами,
 * і на відсутність слів цього класу є окремий тест.
 *
 * **«Авто мало N власників».** Повнота набору МВС не перевірена (межа 1
 * §2.5.6 роадмапу): якщо клас дій не потрапляє у вивантаження, ланцюжок тихо
 * неповний. Тому всюди — «у реєстрі з 2021 року — N дій зі зміною власника».
 *
 * **`not_wanted` замість `unknown`.** Порожній знімок розшуку означає «ми не
 * перевіряли», а не «не в розшуку». Три стани, три різні речення.
 *
 * **Прочерків під пробігом і ДТП.** Полів під них у схемі немає навмисно
 * (критерій 6, задача #920): безкоштовного джерела не існує. Порожнє поле
 * збрехало б, що дані «ще вантажаться», тому замість прочерку — один рядок
 * про те, чого тут немає й чому (`MISSING_DATA_NOTE`).
 */

/** Тон блока — той самий словник, що в решті інтерфейсу. */
export type VehicleReportTone = "alert" | "warn" | "neutral" | "ok";

/** Заголовок і пояснення під нього для стану звіту. */
export interface VehicleReportHeadline {
  /** Заголовний рядок: «Реєстр МВС: знайдено», «VIN продавець не вказав»… */
  headline: string;
  /** Абзац під ним. Ніколи не порожній: кожен стан — названа відповідь. */
  body: string;
  tone: VehicleReportTone;
}

/**
 * Що сказати під кожен стан звіту.
 *
 * `Record<VehicleReportStatus, …>`, а не `switch` із `default`: перелік мусить
 * бути **повним**. Новий стан у контракті має ламати збірку тут, а не тихо
 * провалюватися в `default` і показуватися чужим текстом — рівно та помилка,
 * що вже сталася з `archived` у `lib/notifications/params.ts`, де
 * `as const satisfies` пропустив зниклий член.
 *
 * 🔴 `not_found` — найнебезпечніший текст усієї фічі, і він написаний так, щоб
 * його не можна було прочитати як «усе гаразд»: починається з того, чим стан
 * **не** є.
 */
const STATUS_TEXT: Record<VehicleReportStatus, VehicleReportHeadline> = {
  no_vin: {
    headline: "Продавець не вказав VIN",
    body:
      "Без VIN звірити оголошення з реєстром МВС нема за чим. Це найчастіший " +
      "випадок — VIN вказують приблизно в чверті оголошень, — і він нічого не " +
      "говорить ні про авто, ні про продавця. VIN можна спитати в нього прямо.",
    tone: "neutral",
  },
  invalid_vin: {
    headline: "Те, що вказано як VIN, VIN-ом не є",
    body:
      "У полі VIN написано щось інше: VIN — це рівно 17 знаків без літер I, O " +
      "та Q. Шукати в реєстрі за таким значенням не можна — приблизний збіг дає " +
      "хибні звинувачення на адресу чужих авто. Варто перепитати VIN у продавця.",
    tone: "warn",
  },
  not_a_vehicle: {
    headline: "Це оголошення не про авто",
    body:
      "Звірка з реєстром транспортних засобів стосується лише легкових авто. " +
      "Для цієї категорії реєстру не існує.",
    tone: "neutral",
  },
  not_found: {
    headline: "У реєстрі МВС цього VIN немає",
    body:
      "Це не означає, що з авто все гаразд. Реєстр МВС веде реєстраційні дії " +
      "з 2021 року: якщо відтоді авто не міняло власника, не перереєстровувалося " +
      "й не знімалося з обліку — у вивантаженні його просто немає. Так буває " +
      "приблизно з кожним п'ятим правильно вказаним VIN. Про те, що було з авто " +
      "до 2021 року чи поза реєстраційними діями, ця відповідь не каже нічого.",
    tone: "neutral",
  },
  found: {
    headline: "У реєстрі МВС знайдено записи за цим VIN",
    body:
      "Нижче — те, що реєстр знає про це авто, поруч із тим, що каже " +
      "оголошення. ⚠️ Це дії з 2021 року, а не повна історія авто: раніших дій " +
      "у вивантаженні немає.",
    tone: "ok",
  },
};

/**
 * Один рядок про те, чого в цій панелі немає й не буде.
 *
 * Критерій 6 місії: людина приходить сюди за пробігом і ДТП — саме це було в
 * меті місії, — а їх тут немає й не з'явиться. Промовчати означало б залишити
 * людину чекати; намалювати прочерк означало б сказати «ще вантажиться».
 * Тому — одне речення про те, чого немає і чому.
 */
export const MISSING_DATA_NOTE: string =
  "Пробігу й даних про ДТП тут немає: безкоштовного джерела для них не існує, " +
  "а в наборі МВС немає навіть колонки пробігу. Пробіг, який пише продавець, " +
  "реєстр не підтверджує — перевірити його можна лише на СТО.";

/** Вердикт розшуку: заголовок, пояснення й тон. */
export interface WantedText {
  headline: string;
  body: string;
  tone: VehicleReportTone;
}

/**
 * Три стани розшуку — три різні твердження.
 *
 * 🔴 `unknown` тут **не** дублює `not_wanted`. Порожній знімок розшуку означає
 * «ми не перевіряли», а не «не в розшуку»; зрівняти їх означало б дати
 * обіцянку, якої ми не давали. `Record<WantedVerdict, …>` — щоб четвертий стан
 * ламав збірку.
 */
const WANTED_TEXT: Record<WantedVerdict, WantedText> = {
  wanted: {
    headline: "Цей VIN є в реєстрі розшуку",
    body:
      "Повний 17-знаковий VIN точно збігся із записом реєстру розшуку " +
      "Національної поліції. Купівля такого авто — це щонайменше вилучення на " +
      "першій же перевірці. Перед будь-якими діями варто звернутися до поліції.",
    tone: "alert",
  },
  not_wanted: {
    headline: "У реєстрі розшуку цього VIN немає",
    body:
      "Збігу з наявним у нас знімком реєстру розшуку немає. Знімок не " +
      "оновлюється щохвилини, тож свіжу заяву він ще може не містити.",
    tone: "ok",
  },
  unknown: {
    headline: "Розшук перевірити не вдалося",
    body:
      "⚠️ Це не «не в розшуку». Перевіряти не було за чим (немає валідного VIN) " +
      "або знімок реєстру розшуку в нас відсутній — у будь-якому разі ми нічого " +
      "не перевіряли й нічого не стверджуємо.",
    tone: "neutral",
  },
};

/** Скільки в реєстрі дій зі зміною власника — реченням, яке не перебільшує. */
export function ownerChangesText(count: number | null | undefined): string | null {
  if (count === null || count === undefined) {
    return null;
  }
  if (count === 0) {
    // Нуль тут — це відповідь, а не порожнеча: записи за VIN є, але жоден із
    // них власника не міняв.
    return "У реєстрі з 2021 року немає жодної дії зі зміною власника.";
  }
  const actions = plural(count, "дія", "дії", "дій");
  const changes = plural(count, "зміною", "змінами", "змінами");
  // 🔴 «Дій зі зміною власника», а не «власників»: повнота набору не
  // перевірена, тож сильніше твердження дані не витримують.
  return `У реєстрі з 2021 року — ${count} ${actions} зі ${changes} власника.`;
}

/** Попередження про вибраковку — другий за силою негативний сигнал панелі. */
export const SCRAPPED_NOTE: string =
  "У реєстрі є зняття з обліку через вибракування. Таке авто не може бути " +
  "зареєстроване знову: формально його вже не існує.";

/**
 * Назва реєстраційної дії для рядка списку.
 *
 * `name: null` — це коду немає в довіднику МВС, а не дірка в даних. Показати
 * голий код («315») означало б показати людині машинне число, порожнє місце —
 * зробити рядок схожим на збій. Тому нейтральне «інша реєстраційна дія»:
 * чесно каже, що дія була, і не вдає, ніби ми знаємо яка.
 */
export function actionName(action: RegistryAction): string {
  const name = action.name?.trim();
  if (!name) {
    return "інша реєстраційна дія";
  }
  // У реєстрі назви записані капслоком — читати їх так важко, а міняти
  // всередині не можна: це дослівна цитата з довідника.
  return name.charAt(0) + name.slice(1).toLocaleLowerCase("uk-UA");
}

/** Короткий ярлик класу дії — щоб зміну власника було видно в списку одразу. */
const GROUP_LABELS: Record<VehicleOperGroup, string | null> = {
  owner_change: "зміна власника",
  first_registration: "первинна реєстрація",
  technical: null,
  deregistration: "зняття з обліку",
  unknown: null,
};

/** Ярлик групи або `null`, коли додавати до назви нема чого. */
export function actionGroupLabel(group: VehicleOperGroup): string | null {
  return GROUP_LABELS[group];
}

/** Дата реєстраційної дії: приходить як `date`, не `datetime`. */
const dateFormatter = new Intl.DateTimeFormat("uk-UA", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "Europe/Kyiv",
});

/**
 * `2023-04-17` → «17 квіт. 2023 р.».
 *
 * Дата в реєстрі — календарна, без часу, тому вона розбирається як UTC-північ
 * і друкується без години: дописати «00:00» означало б вигадати точність.
 */
export function formatRegistryDate(iso: string): string {
  const date = new Date(`${iso}T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? "—" : dateFormatter.format(date);
}

/** Назви полів атрибутів — у тому порядку, в якому їх читають. */
const ATTRIBUTE_LABELS: Record<keyof VehicleAttributes, string> = {
  brand: "Марка",
  model: "Модель",
  make_year: "Рік випуску",
  color: "Колір",
  body: "Кузов",
  fuel: "Пальне",
  capacity: "Об'єм двигуна",
};

/** Порядок рядків у таблиці звірки. `Record` вище гарантує, що жодне не забуте. */
const ATTRIBUTE_ORDER: readonly (keyof VehicleAttributes)[] = [
  "brand",
  "model",
  "make_year",
  "color",
  "body",
  "fuel",
  "capacity",
];

/** Один рядок звірки: що каже реєстр, що каже оголошення і чи це те саме. */
export interface AttributeRow {
  key: keyof VehicleAttributes;
  label: string;
  /** Значення з реєстру. `null` — реєстр цього поля не заповнив. */
  registry: string | null;
  /** Значення з оголошення. `null` — продавець його не вказав. */
  listing: string | null;
  /**
   * 🔴 Розбіжність — найсильніший сигнал, який фіча взагалі дає («продавець
   * каже 2010, реєстр каже 2008»). `true` **лише** коли обидва боки сказали
   * щось і сказали різне: відсутнє значення — це не розбіжність, а мовчання.
   */
  mismatch: boolean;
}

/** Об'єм двигуна приходить у см³ — і підписаний саме так, не в літрах. */
function attributeValue(
  attributes: VehicleAttributes | null | undefined,
  key: keyof VehicleAttributes,
): string | null {
  const raw = attributes?.[key];
  if (raw === null || raw === undefined || raw === "") {
    return null;
  }
  if (key === "capacity") {
    return `${raw} см³`;
  }
  return String(raw).trim() || null;
}

/**
 * Чи два значення — про одне й те саме.
 *
 * Порівняння нормалізоване до регістру й пробілів навмисно: реєстр пише
 * «VOLKSWAGEN», оголошення — «Volkswagen», і підсвітити це як розбіжність
 * означало б потопити справжні розбіжності в шумі. Глибше нормалізувати
 * (транслітерація, синоніми кольорів) ми не беремося: краще зайвий раз
 * показати різницю, ніж мовчки звести «СІРИЙ» і «сірий металік».
 */
function sameValue(registry: string, listing: string): boolean {
  const normalize = (value: string) => value.toLocaleLowerCase("uk-UA").replace(/\s+/g, " ").trim();
  return normalize(registry) === normalize(listing);
}

/**
 * Таблиця звірки «реєстр проти оголошення».
 *
 * Рядок, де мовчать обидва боки, викидається: сім прочерків поспіль нічого не
 * додають. Рядок, де говорить хоч один, лишається — навіть коли другий бік
 * мовчить, бо «реєстр каже ДИЗЕЛЬНЕ, продавець не вказав» теж корисно.
 */
export function attributeRows(report: VehicleReportRead): AttributeRow[] {
  const rows: AttributeRow[] = [];
  for (const key of ATTRIBUTE_ORDER) {
    const registry = attributeValue(report.registry, key);
    const listing = attributeValue(report.listing, key);
    if (registry === null && listing === null) {
      continue;
    }
    rows.push({
      key,
      label: ATTRIBUTE_LABELS[key],
      registry,
      listing,
      mismatch: registry !== null && listing !== null && !sameValue(registry, listing),
    });
  }
  return rows;
}

/** Скільки рядків звірки розійшлося — щоб сказати це вголос над таблицею. */
export function mismatchSummary(rows: AttributeRow[]): string | null {
  const count = rows.filter((row) => row.mismatch).length;
  if (count === 0) {
    return null;
  }
  const word = plural(count, "розбіжність", "розбіжності", "розбіжностей");
  return `Знайдено ${count} ${word} між оголошенням і реєстром — підсвічено нижче.`;
}

/** Мінімальний лаг публікації набору МВС, днів. Нижче цього числа не буває. */
const PUBLICATION_LAG_DAYS = 11;

/**
 * Звідки дані й наскільки вони свіжі.
 *
 * ⚠️ Лаг публікації набору — **від 11 днів**, тому слів «актуально на
 * сьогодні» тут немає й бути не може: дія, вчинена цього тижня, у відповіді ще
 * не з'явиться. Атрибуція береться з поля `attribution` дослівно — цього
 * вимагає CC BY 4.0, і вигадувати своє формулювання клієнту не можна.
 */
export function freshnessText(report: VehicleReportRead): string[] {
  const lines: string[] = [];
  if (report.registry_updated_at) {
    lines.push(`Реєстр оновлено ${formatDateTimeFull(report.registry_updated_at)}.`);
  }
  if (report.imported_at) {
    lines.push(`Ми завантажили цей набір ${formatDateTimeFull(report.imported_at)}.`);
  }
  if (lines.length > 0) {
    lines.push(
      `⚠️ Це не стан на сьогодні: набір публікують із запізненням від ` +
        `${PUBLICATION_LAG_DAYS} днів, тож недавніх дій у ньому ще немає.`,
    );
  }
  return lines;
}

/** Чи взагалі є що показувати в блоці зі звіркою і списком дій. */
export function hasRegistryData(report: VehicleReportRead): boolean {
  return report.status === "found";
}

/** Заголовок і пояснення під стан звіту. */
export function statusText(status: VehicleReportStatus): VehicleReportHeadline {
  return STATUS_TEXT[status];
}

/** Текст вердикту розшуку. */
export function wantedText(verdict: WantedVerdict): WantedText {
  return WANTED_TEXT[verdict];
}
