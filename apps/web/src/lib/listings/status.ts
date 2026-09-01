import type { ListingStatus } from "@/lib/api/types";

/**
 * Словник станів оголошення — один на весь застосунок.
 *
 * Стан приходить із API (`ListingStatus`) і показується у трьох місцях: у
 * стрічці фільтра, у рядку історії та на сторінці історії оголошення. Доки
 * кожне з них тримало власний `switch`, збігалися вони тільки за
 * домовленістю — і `archived` цю домовленість зламав: у стрічці він читався
 * як «стан невідомий», а в історії взагалі як «Активне», бо обидві гілки
 * `default` мовчки ловили новий член об'єднання. Тип цього не спіймав і
 * спіймати не міг.
 *
 * Тому мапа тут повна (`Record<ListingStatus, …>`, без `default`): новий стан
 * у схемі відтепер ламає збірку в одному місці замість того, щоб тихо
 * прикинутися чимось іншим у трьох.
 *
 * ⚠️ **`archived` — не «глибше видалено», а межа персональних даних.**
 * Оголошення так само не продається; змінилося те, що ми його більше не
 * перевіряємо, а ім'я продавця з рядка вичищене. Назва, ціна й історія змін
 * лишаються читними — саме тому підпис говорить про архів, а не про глибше
 * видалення (`README`, розділ «Життєвий цикл оголошення»).
 */
export interface ListingStatusLabel {
  label: string;
  /** Варіант значка — той самий словник кольорів, що й у решті інтерфейсу. */
  variant: "secondary" | "destructive" | "outline";
}

const LISTING_STATUS_LABELS: Record<ListingStatus, ListingStatusLabel> = {
  active: { label: "Активне", variant: "secondary" },
  removed: { label: "Видалено", variant: "destructive" },
  archived: { label: "В архіві", variant: "outline" },
  unknown: { label: "Стан невідомий", variant: "outline" },
};

export function listingStatusLabel(status: ListingStatus): ListingStatusLabel {
  return LISTING_STATUS_LABELS[status];
}
