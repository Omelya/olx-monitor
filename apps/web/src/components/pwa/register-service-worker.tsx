"use client";

import { useEffect } from "react";

/**
 * Реєстрація service worker'а — єдине місце, звідки це робиться.
 *
 * Компонент нічого не малює й живе в кореневому layout: SW потрібен і до
 * входу (щоб застосунок можна було встановити з екрана логіну), і після
 * (щоб приходив push).
 *
 * **Чому після `load`, а не одразу.** Реєстрація тягне з мережі сам `sw.js`, а
 * потім — три файли precache. На першому відкритті це конкуренція за канал із
 * рендером сторінки, і виграє від неї ніхто. Затримка коштує нам нічого: push
 * усе одно вмикають руками на `/channels`, а не в першу секунду візиту.
 *
 * **Чому не `next-pwa` й не Workbox.** Кешувати ми свідомо майже нічого не
 * кешуємо (див. докстрінг `public/sw.js`), тож генератор стратегій тут не
 * потрібен — потрібен рівно один `register()`.
 */
export function RegisterServiceWorker() {
  useEffect(() => {
    if (!("serviceWorker" in navigator)) {
      return;
    }

    const register = () => {
      navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch((error) => {
        // Найчастіша причина — HTTPS: браузери реєструють SW лише на
        // захищеному з'єднанні, і `localhost` тут єдиний виняток. На VPS без
        // сертифіката це впаде саме тут (див. README, «Розгортання»).
        console.warn("[pwa] service worker не зареєструвався", error);
      });
    };

    if (document.readyState === "complete") {
      register();
      return;
    }
    window.addEventListener("load", register, { once: true });
    return () => window.removeEventListener("load", register);
  }, []);

  return null;
}
