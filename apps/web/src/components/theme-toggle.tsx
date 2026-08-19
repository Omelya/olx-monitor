"use client";

import { MonitorIcon, MoonIcon, SunIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";

/**
 * Перемикач теми з **трьох** станів: система → світла → темна → знову система.
 *
 * Двох станів (світла ↔ темна) було замало, і це не дрібниця. Застосунок
 * стартує з `defaultTheme="system"`, тобто новий користувач одразу отримує тему
 * свого телефона. Але перший же клік по перемикачу клав у localStorage явний
 * вибір — і повернутися в «як у системі» ставало неможливо взагалі: ані
 * кліками, ані з часом. Людина, яка ввечері натиснула «темна», лишалася з нею
 * і вранці, коли телефон уже давно перемкнувся на світлу.
 *
 * Цикл, а не меню: перемикач живе в шапці поруч із «Вийти», станів лише три, і
 * випадний список коштував би зайвого дотику на телефоні заради вибору, який
 * усе одно робиться раз.
 *
 * ⚠️ `theme` і `resolvedTheme` — різні речі, і плутати їх тут не можна.
 * `theme` — те, що **обрав користувач** (`"system" | "light" | "dark"`),
 * `resolvedTheme` — те, що з цього **вийшло** (`"light" | "dark"`, бо систему
 * вже розкрито). Іконка й `aria-label` показують саме `theme`: інакше в режимі
 * «система» кнопка малювала б сонце чи місяць і брехала б, ніби вибір зроблено.
 */

/** Порядок циклу. Система перша: це стан за замовчуванням, і повертатися треба саме до нього. */
const ORDER = ["system", "light", "dark"] as const;

type ThemeChoice = (typeof ORDER)[number];

/**
 * Наступний стан у циклі — таблицею, а не арифметикою по індексу.
 * Так порядок «система → світла → темна → система» видно очима, а не
 * вираховується з `% ORDER.length`, і компілятор гарантує, що для кожного
 * стану наступний узагалі є.
 */
const NEXT: Record<ThemeChoice, ThemeChoice> = {
  system: "light",
  light: "dark",
  dark: "system",
};

const LABELS: Record<ThemeChoice, string> = {
  system: "Тема: як у системі. Перемкнути на світлу",
  light: "Тема: світла. Перемкнути на темну",
  dark: "Тема: темна. Перемкнути на системну",
};

const ICONS: Record<ThemeChoice, typeof MonitorIcon> = {
  system: MonitorIcon,
  light: SunIcon,
  dark: MoonIcon,
};

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const [mounted, setMounted] = useState(false);

  useEffect(() => setMounted(true), []);

  // До монтування рендериться заглушка того ж розміру: на сервері обрана тема
  // невідома (вона в localStorage), і будь-яка іконка дала б і розбіжність
  // гідратації, і стрибок верстки в шапці.
  if (!mounted) {
    return <div className="size-8" aria-hidden />;
  }

  const current = isThemeChoice(theme) ? theme : "system";
  const Icon = ICONS[current];

  return (
    <Button
      variant="ghost"
      size="icon"
      onClick={() => setTheme(NEXT[current])}
      aria-label={LABELS[current]}
      // Стан читається тестами й скрінрідерами без розбору тексту підпису.
      data-theme-choice={current}
    >
      <Icon aria-hidden />
    </Button>
  );
}

function isThemeChoice(value: string | undefined): value is ThemeChoice {
  return ORDER.includes(value as ThemeChoice);
}
