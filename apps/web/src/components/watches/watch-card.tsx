"use client";

import { ClockIcon, FileSearchIcon, HistoryIcon, ImageOffIcon, PencilIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useOptimistic, useState, useTransition } from "react";
import { toast } from "sonner";

import { RelativeTime } from "@/components/relative-time";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { DeleteWatchDialog } from "@/components/watches/delete-watch-dialog";
import { WatchEditForm } from "@/components/watches/watch-edit-form";
import type { WatchRead } from "@/lib/api/types";
import { formatCheckInterval, formatMoney } from "@/lib/format";
import { historyListingRoute, LOGIN_ROUTE, watchElementId } from "@/lib/routes";
import { setWatchActiveAction } from "@/lib/watches/actions";
import { watchErrorCopy } from "@/lib/watches/errors";
import { removalNotice } from "@/lib/watches/grace";
import { cn } from "@/lib/utils";

/**
 * Одне стеження у списку: фото, заголовок, ціна, період, прапорці й статус.
 *
 * ## Три статуси мають читатися **різно** — це суть картки
 *
 * * `active` — звичайна картка;
 * * `gone` — приглушена врізка «оголошення знято, перевіряємо ще 24 години».
 *   Без цього рядка стеження виглядає завислим: OLX відповів 410, картка
 *   потьмяніла, і людина не знає, чи сервіс іще щось робить. Тон — приглушений,
 *   а не червоний: нічого не зламано, і від людини тут **не чекають дії**;
 * * `deleted` — картка **лишається в списку** зі статусом «Видалено» (пряма
 *   вимога ТЗ: зникла картка виглядала б як втрачені дані) і виглядає
 *   неактивною.
 *
 * ⚠️ **У `deleted` немає кнопки «Редагувати».** Бекенд приймає для такого
 * стеження `PATCH` тільки з `is_active`, решта полів → 409 `watch_deleted`
 * (`app/api/routes/watches.py`). Показати олівець означало б вести людину в
 * гарантовану помилку; лишається вимкнути або видалити — і саме ці дві дії
 * картка й показує.
 *
 * Оптимістичний стан перемикача живе тут, а не всередині `Switch`, з тієї ж
 * причини, що й у `filter-card.tsx`: від нього залежить вигляд усієї картки.
 */
export function WatchCard({ watch }: { watch: WatchRead }) {
  const router = useRouter();
  const [isActive, setOptimisticActive] = useOptimistic(watch.is_active);
  const [pending, startTransition] = useTransition();
  const [editing, setEditing] = useState(false);

  const { listing } = watch;
  const isDeleted = watch.status === "deleted";
  const isGone = watch.status === "gone";
  // Приглушуємо і вимкнене вручну, і те, що вже ніколи не перевірятиметься.
  const dimmed = !isActive || isDeleted;
  const price = formatMoney(listing.price, listing.currency);

  const toggle = (next: boolean) => {
    startTransition(async () => {
      setOptimisticActive(next);
      const result = await setWatchActiveAction(watch.id, next);
      if (result.ok) {
        return;
      }
      if (result.code === "unauthorized") {
        router.replace(`${LOGIN_ROUTE}?reason=expired`);
        return;
      }
      // Найчастіша причина — ліміт активних стежень; текст із того самого
      // словника кодів, що й у формі.
      const copy = watchErrorCopy(result);
      toast.error(copy.message, copy.hint ? { description: copy.hint } : undefined);
    });
  };

  return (
    <li
      id={watchElementId(watch.id)}
      className={cn("bg-card rounded-xl border p-3 sm:p-4", dimmed && "opacity-60")}
      data-status={watch.status}
    >
      <div className="flex gap-3">
        <Thumbnail url={listing.photo_url} title={listing.title} />

        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex items-start gap-3">
            <h3 className="min-w-0 flex-1 leading-snug font-medium">
              <a
                href={listing.url}
                target="_blank"
                rel="noreferrer noopener"
                className="focus-visible:ring-ring line-clamp-2 rounded-sm hover:underline focus-visible:ring-3 focus-visible:outline-none"
              >
                {listing.title}
              </a>
            </h3>

            {/*
              Вимкнути можна навіть `deleted` — це єдине поле, яке бекенд для
              нього приймає, і глуха відмова тут лишала б людині тільки
              видалення разом з історією.
            */}
            <Switch
              checked={isActive}
              onCheckedChange={toggle}
              disabled={pending}
              aria-label={
                isActive
                  ? `Призупинити стеження за «${listing.title}»`
                  : `Відновити стеження за «${listing.title}»`
              }
              className="shrink-0"
            />
          </div>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            <p className="text-sm font-medium">{price ?? "Ціну не вказано"}</p>
            <WatchStatusBadge status={watch.status} isActive={isActive} />
          </div>

          <NotifyBadges watch={watch} />
        </div>
      </div>

      {/*
        Ключовий рядок фічі. Приглушена врізка, а не червона помилка: людина
        нічого не зламала, і від неї тут нічого не потрібно — це просто те,
        чого вона інакше не знає (`lib/watches/grace.ts`).
      */}
      {isGone ? (
        <p className="bg-muted/60 text-muted-foreground mt-3 rounded-lg px-3 py-2 text-xs leading-relaxed">
          {removalNotice(watch.removed_grace_period_seconds)}
        </p>
      ) : null}

      {isDeleted ? (
        <p className="bg-muted/60 text-muted-foreground mt-3 rounded-lg px-3 py-2 text-xs leading-relaxed">
          Оголошення не повернулося за час перевірки — більше ми його не перевіряємо. Картка
          лишається, щоб сповіщення за ним не втратили початок в історії.
        </p>
      ) : null}

      <div className="text-muted-foreground mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        <span className="inline-flex items-center gap-1">
          <ClockIcon aria-hidden className="size-3.5" />
          {isDeleted
            ? "перевірки завершено"
            : isActive
              ? formatCheckInterval(watch.check_interval_seconds)
              : "призупинено"}
        </span>
        <span className="inline-flex items-center gap-1">
          <HistoryIcon aria-hidden className="size-3.5" />
          {watch.last_checked_at ? (
            <>
              перевірено <RelativeTime iso={watch.last_checked_at} />
            </>
          ) : (
            "ще не перевірялося"
          )}
        </span>

        {/*
          Той самий вхід, що й у картці стрічки, і з тієї ж причини: стеження
          саме по собі сповіщень не створює, тож до правки сторінка оголошення
          (а з нею й звіт МВС із вердиктом розшуку) віддавала на такі авто 404.
          Підпис нейтральний — категорії стеження теж не знає.
        */}
        <Link
          href={historyListingRoute(listing.id)}
          className="hover:text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm focus-visible:ring-3 focus-visible:outline-none"
        >
          <FileSearchIcon aria-hidden className="size-3.5" />
          Що ми знаємо
        </Link>

        <span className="ml-auto flex items-center gap-1">
          {/*
            ⚠️ Олівця немає у `deleted` навмисно: бекенд відповів би 409
            `watch_deleted` на будь-яке поле, крім `is_active`.
          */}
          {isDeleted ? null : (
            <button
              type="button"
              onClick={() => setEditing((open) => !open)}
              aria-expanded={editing}
              aria-label={`Редагувати стеження за «${listing.title}»`}
              className="hover:text-foreground focus-visible:ring-ring inline-flex size-8 items-center justify-center rounded-lg focus-visible:ring-3 focus-visible:outline-none"
            >
              <PencilIcon aria-hidden className="size-4" />
            </button>
          )}
          <DeleteWatchDialog watchId={watch.id} title={listing.title} />
        </span>
      </div>

      {editing && !isDeleted ? (
        <WatchEditForm watch={watch} onDone={() => setEditing(false)} />
      ) : null}
    </li>
  );
}

/**
 * Що зі стеженням зараз.
 *
 * Статус стеження, а не оголошення: `listing.status` каже про OLX, а людину
 * цікавить, чи ми ще перевіряємо. Розбирається переліком із явним `default` —
 * той самий прийом, що в `notification-card.tsx`: новий статус має впасти в
 * очі, а не тихо прикинутися активним.
 */
function WatchStatusBadge({
  status,
  isActive,
}: {
  status: WatchRead["status"];
  isActive: boolean;
}) {
  switch (status) {
    case "gone":
      return <Badge variant="outline">Знято з публікації</Badge>;
    case "deleted":
      return <Badge variant="destructive">Видалено</Badge>;
    case "active":
      return isActive ? (
        <Badge variant="secondary">Стежимо</Badge>
      ) : (
        <Badge variant="outline">Призупинено</Badge>
      );
    default:
      return <Badge variant="outline">{status}</Badge>;
  }
}

/**
 * Про що сповіщаємо — тільки увімкнені прапорці.
 *
 * Показувати всі три з перекресленими вимкненими означало б витратити рядок на
 * те, чого не буде; людину цікавить, про що їй напишуть.
 *
 * ⚠️ Цільова ціна вбудована в ярлик «ціна», а не стоїть окремим: вона не є
 * четвертою подією — вона звужує ту саму. Окремий ярлик поруч читався б як
 * «сповіщатимемо ще й про поріг», тобто рівно навпаки.
 */
function NotifyBadges({ watch }: { watch: WatchRead }) {
  const target = formatMoney(watch.target_price, watch.target_currency);
  const enabled = [
    watch.notify_price ? (target ? `ціна нижче ${target}` : "ціна") : null,
    watch.notify_content ? "опис і заголовок" : null,
    watch.notify_removed ? "зняття" : null,
  ].filter((label): label is string => label !== null);

  if (enabled.length === 0) {
    return null;
  }

  return (
    <ul className="flex flex-wrap gap-1.5">
      {enabled.map((label) => (
        <li key={label}>
          <Badge variant="outline">{label}</Badge>
        </li>
      ))}
    </ul>
  );
}

/**
 * Фото оголошення. Той самий розмір і поведінка, що в історії сповіщень.
 *
 * `<img>`, а не `next/image`: домен CDN OLX змінюється, а розмір уже підставлено
 * в шаблон на бекенді — оптимізувати нема чого.
 */
function Thumbnail({ url, title }: { url: string | null | undefined; title: string }) {
  if (!url) {
    return (
      <div className="bg-muted text-muted-foreground flex size-28 shrink-0 items-center justify-center rounded-lg sm:size-36">
        <ImageOffIcon aria-hidden className="size-7" />
        <span className="sr-only">Без фото</span>
      </div>
    );
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element -- фото з CDN OLX, розмір уже в URL
    <img
      src={url}
      alt={title}
      loading="lazy"
      decoding="async"
      className="bg-muted size-28 shrink-0 rounded-lg object-cover sm:size-36"
    />
  );
}
