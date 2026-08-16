import type { MetadataRoute } from "next";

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
 * `prefers-color-scheme`, тож у ньому — колір світлої теми (його бачить
 * системний UI при встановленні), а перемикання світла й темряви робить
 * `viewport.themeColor` у `layout.tsx`.
 */
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "OLX Monitor",
    short_name: "OLX Monitor",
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
