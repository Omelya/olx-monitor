import type { MetadataRoute } from "next";

import { BRAND } from "@/lib/brand";

/**
 * Маніфест PWA — те, що робить сайт «застосунком», який можна поставити на
 * екран «Додому».
 *
 * Файлом, а не роутом, його теж можна було б покласти в `public/`, але тоді
 * назва й кольори жили б у двох місцях: тут і в `layout.tsx`. Next.js віддає
 * цей модуль як `/manifest.webmanifest` і сам дописує `<link rel="manifest">`
 * у `<head>`.
 *
 * Рішення, які варто пояснити.
 *
 * **`display: standalone`** — без адресного рядка. Це не косметика: на iOS
 * push працює **тільки** для застосунку, доданого на екран «Додому», а
 * додається він саме за цим полем.
 *
 * **`start_url: /filters`, а не `/`.** Корінь редіректить на список фільтрів
 * або на вхід; зайвий редірект на старті — це порожній екран на пів секунди
 * щоразу, коли людина відкриває іконку.
 *
 * **Дві іконки з `purpose: maskable`.** Android обрізає іконку під форму
 * системи (аж до кола) і, якщо жодна не позначена `maskable`, домальовує
 * навколо неї білу плашку. Наш `icon-maskable-512` має 20% поля з кожного
 * боку саме під це обрізання (див. `public/icons/icon.svg`).
 *
 * **`theme_color` тут один, а в `<meta>` їх два.** Маніфест не вміє
 * `prefers-color-scheme`: у специфікації немає ні медіа-запитів, ні пари
 * значень — поле одне й статичне. Тож тут лишається колір **світлої** теми
 * (його бачить системний UI у момент встановлення: splash-екран Android і
 * картка «додати застосунок», коли сторінка ще не відрендерилася й метатегів
 * ніхто не читав), а перемикання світла й темряви робить `viewport.themeColor`
 * у `layout.tsx` — двома записами з `prefers-color-scheme`.
 *
 * ⚠️ Не «лагодьте» це, поставивши сюди `#0a0a0a`: темна тема від цього не
 * покращиться (смугу панелей і так фарбують метатеги), а світла зламається —
 * Android візьме темний колір і для неї теж. Розбір межі повністю:
 * `apps/web/README.md`, розділ «Тема: три стани й де проходить межа з PWA».
 */
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: BRAND,
    short_name: BRAND,
    description: "Моніторинг оголошень OLX за вашими фільтрами",
    lang: "uk",
    dir: "ltr",
    start_url: "/filters",
    scope: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#ffffff",
    theme_color: "#ffffff",
    categories: ["shopping", "utilities"],
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      {
        src: "/icons/icon-maskable-512.png",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
  };
}
