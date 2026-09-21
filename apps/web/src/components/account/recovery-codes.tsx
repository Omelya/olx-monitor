"use client";

import { CheckIcon, CopyIcon, DownloadIcon, TriangleAlertIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { BRAND } from "@/lib/brand";

/**
 * Список кодів відновлення — екран, який людина бачить рівно один раз.
 *
 * 🔴 **Про «один раз» сказано словами, а не значком.** У базі лежать самі
 * argon2-хеші, тобто показати цей список удруге фізично неможливо: єдине, що
 * лишиться, — згенерувати новий і погасити цей. Людина, яка закриє екран, не
 * зберігши коди, втратить їх остаточно, і дізнатися про це вона має **до**
 * того, як закриє, а не після.
 *
 * Тому тут три речі підряд: попередження зверху, самі коди великим
 * моноширинним шрифтом (їх переписують з екрана вручну — це нормальний
 * сценарій), і два способи зберегти, які не вимагають нічого набирати.
 *
 * **Завантаження робиться через `Blob`, а не через посилання на бекенд.** Коди
 * вже в браузері, і другий похід по них означав би другу відповідь із
 * таємницею — саме те, чого бекенд не робить навмисно.
 */
export function RecoveryCodes({ codes, email }: { codes: string[]; email?: string }) {
  const [copied, setCopied] = useState(false);

  const asText = codes.join("\n");

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(asText);
      setCopied(true);
      // Галочка гасне сама: постійна вона читалася б як «збережено назавжди»,
      // а буфер обміну переживе хіба що до наступного копіювання.
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Буфер може бути недоступний (відмова в дозволі, http-контекст). Це не
      // привід показувати помилку: коди на екрані, їх видно, а поруч є
      // завантаження файлом.
    }
  };

  const download = () => {
    const header = [
      `Коди відновлення «${BRAND}»`,
      email ? `Акаунт: ${email}` : null,
      "Кожен код працює один раз. Зберігайте цей файл у надійному місці.",
      "",
    ]
      .filter(Boolean)
      .join("\n");
    const blob = new Blob([`${header}${asText}\n`], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "znaido-recovery-codes.txt";
    link.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-4">
      <p
        role="alert"
        className="border-destructive/30 bg-destructive/10 text-destructive flex items-start gap-2 rounded-lg border px-3 py-2 text-sm"
      >
        <TriangleAlertIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
        <span>
          <b>Збережіть коди зараз — більше ми їх не покажемо.</b> Вони замінюють код із застосунку,
          якщо телефон загубився. Кожен працює один раз.
        </span>
      </p>

      {/* Ім'я для тестів: на цьому ж екрані є ще й нумерований список кроків
          підключення, і «список у секції» ловив би обидва. */}
      <ul
        data-testid="recovery-codes"
        className="bg-muted grid grid-cols-2 gap-x-4 gap-y-2 rounded-lg p-4 font-mono text-sm select-all"
      >
        {codes.map((code) => (
          <li key={code}>{code}</li>
        ))}
      </ul>

      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="outline" onClick={copy}>
          {copied ? (
            <CheckIcon aria-hidden data-icon="inline-start" />
          ) : (
            <CopyIcon aria-hidden data-icon="inline-start" />
          )}
          {copied ? "Скопійовано" : "Скопіювати"}
        </Button>
        <Button type="button" variant="outline" onClick={download}>
          <DownloadIcon aria-hidden data-icon="inline-start" />
          Завантажити файлом
        </Button>
      </div>
    </div>
  );
}
