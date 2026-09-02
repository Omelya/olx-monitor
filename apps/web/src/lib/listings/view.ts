/**
 * Вигляд списку оголошень: рядками чи плиткою.
 *
 * Словник спільний для сервера й клієнта, тож лежить окремо від компонентів:
 * його читає і сторінка (щоб віддати серверний рендер уже в потрібному
 * вигляді), і перемикач, і серверна дія, яка зберігає вибір у профіль.
 *
 * Значення ті самі, що в API (`app/models/user.py::LIST_VIEWS`) — це те, що
 * їде в `PATCH /me/preferences`, тому перекладати їх нема куди й нема навіщо.
 */

export const LIST_VIEWS = ["list", "grid"] as const;

export type ListView = (typeof LIST_VIEWS)[number];

/**
 * Вигляд для тих, хто нічого не обирав, — рядки.
 *
 * Збігається з дефолтом колонки в БД. Тримати обидва однаковими важливо:
 * саме цей вигляд бачить людина в перший міліметр до того, як приїде профіль,
 * і розбіжність читалася б як блимання списку на кожному відкритті.
 */
export const DEFAULT_LIST_VIEW: ListView = "list";

/** Чи це відоме нам значення вигляду (те, що прийшло з API, — чужі дані). */
export function isListView(value: unknown): value is ListView {
  return typeof value === "string" && (LIST_VIEWS as readonly string[]).includes(value);
}

/** Значення з API → вигляд. Невідоме чи відсутнє — дефолт, а не помилка. */
export function toListView(value: unknown): ListView {
  return isListView(value) ? value : DEFAULT_LIST_VIEW;
}
