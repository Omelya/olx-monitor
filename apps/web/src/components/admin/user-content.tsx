"use client";

import { EyeIcon } from "lucide-react";
import { useState } from "react";

import { ReasonDialog } from "@/components/admin/reason-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { viewUserContentAction } from "@/lib/admin/users-actions";
import type { ContentFilterRead, UserContentPage } from "@/lib/api/types";

/**
 * Перегляд вмісту чужого акаунта — дія, яку видно в журналі.
 *
 * 🔴 **Окрема кнопка, а не розділ картки, і це те саме рішення, що на
 * бекенді.** Якби фільтри людини малювалися просто на картці, кожне її
 * відкриття було б переглядом чужих даних, і вимога причини перетворилася б на
 * формальність: у журналі лежали б сотні рядків «дивлюсь», серед яких не
 * знайти той єдиний перегляд, заради якого журнал заводили. Розбір — у
 * докстрінгу `app/api/routes/admin_content.py`.
 *
 * 🔴 **У діалозі прямо написано, що перегляд буде записаний — до того, як його
 * зроблять.** Це не перестрахування й не юридичне попередження: людина, яка
 * збирається подивитися чужі пошукові запити, має розуміти, що по цій дії
 * лишиться слід із її іменем, **поки ще може передумати**. Попередження після
 * дії не є попередженням.
 *
 * ⚠️ **Після показу сторінка не перемальовується.** `ReasonDialog` за
 * замовчуванням кличе `router.refresh()`, і тут це змило б з екрана рівно те,
 * що щойно показали, — а повторний показ коштував би ще одного рядка в
 * журналі. Тому дія передає `onSuccess` і тримає результат у власному стані.
 */
export function UserContentViewer({ userId, email }: { userId: number; email: string }) {
  const [content, setContent] = useState<UserContentPage | null>(null);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <ReasonDialog<UserContentPage>
          reasonRequired
          trigger={
            <Button variant="outline" size="sm">
              <EyeIcon aria-hidden data-icon="inline-start" />
              Подивитися вміст
            </Button>
          }
          title="Подивитися вміст акаунта?"
          description={
            <>
              Ви побачите фільтри {email} — їхні назви й пошукові параметри — та оголошення, які ці
              фільтри знайшли. Це особисті дані людини, а не числа по акаунту.
            </>
          }
          reasonHint={
            <>
              <strong>Цей перегляд буде записаний у журнал із вашим ім&apos;ям і причиною.</strong>{" "}
              Рядок побачить і сама людина, чий вміст ви відкриваєте.
            </>
          }
          confirmLabel="Подивитися вміст"
          pendingLabel="Відкриваємо…"
          successMessage="Перегляд записано в журнал"
          onConfirm={(reason) => viewUserContentAction(userId, reason)}
          onSuccess={setContent}
        />
        {content ? (
          <p className="text-muted-foreground text-xs">
            Показано {content.filters.length} із {content.total} фільтрів. Перегляд уже в журналі.
          </p>
        ) : null}
      </div>

      {content ? <ContentList content={content} /> : null}
    </div>
  );
}

function ContentList({ content }: { content: UserContentPage }) {
  if (content.filters.length === 0) {
    return (
      <p className="text-muted-foreground text-sm">
        У цієї людини немає жодного фільтра. Перегляд усе одно записано в журнал — записується сама
        дія, а не її результат.
      </p>
    );
  }

  return (
    <ul className="flex flex-col gap-4" data-testid="user-content">
      {content.filters.map((item) => (
        <FilterCard key={item.id} filter={item} />
      ))}
    </ul>
  );
}

function FilterCard({ filter }: { filter: ContentFilterRead }) {
  return (
    <li className="rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{filter.name}</span>
        <Badge variant={filter.is_active ? "default" : "secondary"}>
          {filter.is_active ? "опитується" : "вимкнений"}
        </Badge>
        <span className="text-muted-foreground text-xs">
          знайдено {filter.listings_total}, показано {filter.listings.length}
        </span>
      </div>

      {/*
        Пошукові параметри — найчутливіше з усього, що тут є, і саме заради них
        маршрут вимагає причину. Показуються як є, без «красивого» переказу:
        адміністратор має бачити те саме, що бачить людина в себе у фільтрі, а
        не наш переспів, у якому легко загубити те, через що фільтр і дивляться.
      */}
      <pre className="bg-muted text-muted-foreground mt-2 overflow-x-auto rounded p-2 text-xs">
        {JSON.stringify(filter.params, null, 2)}
      </pre>

      {filter.listings.length > 0 ? (
        <ul className="mt-2 flex flex-col gap-1">
          {filter.listings.map((listing) => (
            <li key={listing.id} className="text-sm">
              <a
                href={listing.url}
                target="_blank"
                rel="noreferrer noopener"
                className="hover:underline"
              >
                {listing.title}
              </a>
              {listing.price !== null && listing.price !== undefined ? (
                <span className="text-muted-foreground">
                  {" "}
                  — {listing.price} {listing.currency ?? ""}
                </span>
              ) : null}
              {listing.city_name ? (
                <span className="text-muted-foreground">, {listing.city_name}</span>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground mt-2 text-sm">Цей фільтр ще нічого не знайшов.</p>
      )}
    </li>
  );
}
