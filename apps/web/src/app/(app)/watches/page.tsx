import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { InfoHint } from "@/components/ui/tooltip";
import { VerifyEmailNotice } from "@/components/verify-email-notice";
import { WatchCard } from "@/components/watches/watch-card";
import { WatchForm } from "@/components/watches/watch-form";
import { WatchesEmptyState } from "@/components/watches/watches-empty-state";
import { isEmailVerified } from "@/lib/auth/me";
import { pageTitle } from "@/lib/brand";
import { listWatches } from "@/lib/watches/data";
import { formatGracePeriod } from "@/lib/watches/grace";

export const metadata: Metadata = { title: pageTitle("Стеження") };

// Список залежить від користувача, а статус змінює воркер — кешувати нема чого.
export const dynamic = "force-dynamic";

/**
 * Розділ «Стеження» — сусід «Фільтрів», а не їхній режим.
 *
 * Форма додавання стоїть **над списком**, а не за кнопкою на окремій сторінці
 * (як у фільтрів): полів тут чотири, і найчастіший сценарій — «скопіював
 * посилання, вставив, готово». Окрема сторінка коштувала б двох переходів
 * заради одного поля.
 *
 * Порядок карток задає бекенд (найновіші згори) і сторінка його не чіпає:
 * `deleted` **лишається в списку** зі статусом «Видалено» — пряма вимога ТЗ.
 * Ховати такі картки чи зсувати їх униз означало б вирішити за людину, що
 * зникле оголошення її більше не цікавить, — а разом із карткою зникло б і
 * джерело сповіщень у історії.
 */
export default async function WatchesPage() {
  // `/me` тут не додає запиту — layout уже зробив його, і `isEmailVerified`
  // бере відповідь із кешу того самого рендеру (`lib/auth/me.ts`).
  const [result, canCreate] = await Promise.all([listWatches(), isEmailVerified()]);

  if (!result.ok) {
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити стеження" />;
  }

  const watches = result.data;
  const activeCount = watches.filter((watch) => watch.is_active).length;
  // ⚠️ `deleted` теж рахується активним — і це не помилка лічильника, а
  // навмисна згода з бекендом: `WatchService.count_active` рахує так само, і
  // саме за цим числом упреться `MAX_ACTIVE_WATCHES_PER_USER`. Показати тут
  // менше означало б пообіцяти людині слот, якого їй не дадуть.
  //
  // Брехала не цифра, а **обіцянка поруч із нею**: «перевіряємо зміни ціни…»
  // на списку, де є `deleted`, суперечить його ж картці («перевірки
  // завершено»). Тому обіцянку в такому списку не даємо взагалі — рахунок
  // лишається, а рядок каже те, що правда для всіх трьох статусів.
  const hasDeleted = watches.some((watch) => watch.status === "deleted");
  // Тривалість відстрочки — правило сервісу, однакове для всіх стежень (див.
  // опис поля в `WatchRead`), тож перший рядок анітрохи не гірший за решту.
  // Порожній список врізки й так не показує.
  const gracePeriod = watches[0]?.removed_grace_period_seconds;

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        {/*
          Відстрочка після зняття — пояснення, а не відповідь: поки жодне
          оголошення не зняли, воно нікого не стосується, а коли знімуть —
          картка скаже те саме про себе сама (`removalNotice`). Тому тут воно
          під підказкою, а не врізкою на всю ширину внизу сторінки.

          🔴 Підказка стоїть ПОРУЧ із `h1`, а не в ньому: кнопка всередині
          заголовка домішується до його доступного імені, і «Стеження»
          перестає бути «Стеженням» і для скрінрідера, і для тестів.
        */}
        <div className="flex items-center gap-2">
          <h1 className="font-heading text-2xl font-semibold tracking-tight">Стеження</h1>
          {gracePeriod === undefined ? null : (
            <InfoHint label="Що буде, якщо оголошення знімуть">
              Якщо оголошення знімуть, ми не викидаємо стеження одразу: ще{" "}
              {formatGracePeriod(gracePeriod)} перевіряємо, чи воно повернеться, і лише потім
              позначаємо як видалене.
            </InfoHint>
          )}
        </div>
        <p className="text-muted-foreground text-sm">
          {watches.length === 0
            ? "Окреме оголошення, за яким стежимо: ціна, опис і зняття з публікації."
            : hasDeleted
              ? `${activeCount} з ${watches.length} активні. Перевіряємо зміни ціни, опису й зняття з публікації — крім видалених.`
              : `${activeCount} з ${watches.length} активні — перевіряємо зміни ціни, опису й зняття з публікації.`}
        </p>
      </div>

      {canCreate ? (
        <WatchForm />
      ) : (
        // Гейт той самий, що на бекенді (`VerifiedUser`): форму не показуємо
        // взагалі, бо вона гарантовано впреться в 403. Наявні стеження при
        // цьому працюють і лишаються керованими.
        <VerifyEmailNotice>
          Щоб додавати стеження, підтвердіть пошту акаунта. Наявні стеження працюють як завжди — їх
          можна редагувати, призупиняти й видаляти.
        </VerifyEmailNotice>
      )}

      {watches.length === 0 ? (
        <WatchesEmptyState />
      ) : (
        <ul className="space-y-3">
          {watches.map((watch) => (
            <WatchCard key={watch.id} watch={watch} />
          ))}
        </ul>
      )}
    </div>
  );
}
