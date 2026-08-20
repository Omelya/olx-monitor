import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { VerifyEmailNotice } from "@/components/verify-email-notice";
import { WatchCard } from "@/components/watches/watch-card";
import { WatchForm } from "@/components/watches/watch-form";
import { WatchesEmptyState } from "@/components/watches/watches-empty-state";
import { isEmailVerified } from "@/lib/auth/me";
import { listWatches } from "@/lib/watches/data";
import { formatGracePeriod } from "@/lib/watches/grace";

export const metadata: Metadata = { title: "Стеження — OLX Monitor" };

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

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Стеження</h1>
        <p className="text-muted-foreground text-sm">
          {watches.length > 0
            ? `${activeCount} з ${watches.length} активні — перевіряємо зміни ціни, опису й зняття з публікації.`
            : "Окреме оголошення, за яким стежимо: ціна, опис і зняття з публікації."}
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

      {watches.length > 0 ? (
        <InfoNote>
          Кожна перевірка — окремий запит в OLX, тому періоди фіксовані. Якщо оголошення знімуть, ми
          не викидаємо стеження одразу: ще {formatGracePeriod()} перевіряємо, чи воно повернеться, і
          лише потім позначаємо як видалене.
        </InfoNote>
      ) : null}
    </div>
  );
}
