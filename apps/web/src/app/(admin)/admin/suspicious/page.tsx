import { ShieldAlertIcon } from "lucide-react";
import type { Metadata } from "next";

import { MfaRequired } from "@/components/admin/mfa-required";
import { OffsetPagination } from "@/components/admin/offset-pagination";
import { SuspiciousRow } from "@/components/admin/suspicious-row";
import { SuspiciousWindowSwitch } from "@/components/admin/suspicious-window-switch";
import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { listSuspicious } from "@/lib/admin/data";
import {
  parseSuspiciousQuery,
  suspiciousPageHref,
  SUSPICIOUS_PAGE_SIZE,
  type SearchParams,
} from "@/lib/admin/suspicious-params";

export const metadata: Metadata = { title: "Підозрілі — Адмінка" };

export const dynamic = "force-dynamic";

/**
 * Підозрілі акаунти: скор, підстави, кластери.
 *
 * 🔴 **Це інструмент, яким людина вирішуватиме долю інших людей**, і весь
 * екран побудований навколо однієї вимоги: **не давати ухвалити рішення за
 * самим числом**. Тому підстави стоять поруч із кожним рядком і розгорнуті
 * (`suspicious-row.tsx`), тексти пояснень беруться з API дослівно — разом із
 * названими там межами, — а слів «шахрай» чи «порушник» на екрані немає.
 *
 * 🔴 **Сервіс за цим переліком не робить НІЧОГО автоматично** — ні бану, ні
 * сповільнення, ні зниження полиці. Єдина дія лишається ручною й живе в
 * картці акаунта; звідси на неї веде посилання, а кнопки тут немає. Це
 * рішення власника, а не властивість інтерфейсу (див. докстрінг
 * `app/services/antifraud.py`).
 *
 * 🔴 **«Порожньо» ≠ «усе чисто», і про це написано просто на екрані.**
 * Скоринг міряє **сплески** в межах вікна, тож повільний фрод — один акаунт на
 * тиждень із різних адрес — не дає сплеску ніде й у перелік не потрапляє. Так
 * само він не бачить мультиакаунтингу з різних мереж і має стелю охоплення.
 * Порожній список без цього рядка читався б як гарантія, якою він не є.
 */
export default async function AdminSuspiciousPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const query = parseSuspiciousQuery(await searchParams);
  const result = await listSuspicious(query.windowHours, query.offset);

  if (!result.ok) {
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося зібрати перелік" />;
  }

  const {
    items,
    total,
    has_more: hasMore,
    // Вікно беремо з відповіді: бекенд підрізає його стелею, і підпис має
    // називати пораховане, а не бажане.
    window_hours: windowHours,
  } = result.data;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="font-heading text-xl font-medium">Підозрілі акаунти</h1>
          <p className="text-muted-foreground max-w-3xl text-sm leading-relaxed">
            Акаунти, у яких за останні {windowHours} год спрацював хоч один сигнал. Скор — це{" "}
            <strong>наскільки варто подивитися</strong>, а не наскільки винен: сервіс за цим
            переліком нічого не робить автоматично, а єдина дія — ручне блокування в картці.
          </p>
        </div>
        <SuspiciousWindowSwitch current={windowHours} />
      </div>

      {/* 🔴 Застереження стоїть НАД списком, а не під ним: його треба
          прочитати до того, як погляд впаде на перше число. */}
      <InfoNote>
        <strong>Хибні спрацювання тут — очікуваний режим, а не рідкісний збій.</strong> Спільна
        адреса — це NAT провайдера, офіс, гуртожиток, кав&apos;ярня або сім&apos;я; сплеск відмов
        так само виглядає і в акаунта, який <strong>сам є жертвою</strong> чужого перебору. Межі
        кожного сигналу названі в його поясненні нижче — читайте підстави, а не суму.
      </InfoNote>

      {items.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-14 text-center">
          <ShieldAlertIcon aria-hidden className="text-muted-foreground size-10" />
          <p className="font-medium">
            {query.offset > 0 ? "Далі рядків немає" : "За це вікно сигналів не було"}
          </p>
          <p className="text-muted-foreground max-w-xl text-sm leading-relaxed">
            {query.offset > 0
              ? "Ви дійшли до кінця переліку. Поверніться назад, щоб побачити акаунти з вищим скором."
              : "Жоден акаунт не перетнув порогів у цьому вікні."}
          </p>
        </div>
      ) : (
        <>
          <p className="text-muted-foreground text-sm">
            {total.toLocaleString("uk-UA")} акаунтів мають хоч один сигнал. Найвищий скор — згори.
          </p>
          <ul className="flex flex-col gap-3">
            {items.map((account) => (
              <SuspiciousRow key={account.user_id} account={account} />
            ))}
          </ul>
        </>
      )}

      <OffsetPagination
        label="Сторінки переліку підозрілих"
        pageSize={SUSPICIOUS_PAGE_SIZE}
        offset={query.offset}
        shown={items.length}
        hasMore={hasMore}
        total={total}
        hrefFor={(offset) => suspiciousPageHref(query, offset)}
      />

      {/* 🔴 Найважливіший рядок сторінки, і саме тому він стоїть і тоді, коли
          список порожній: без нього порожнеча читається як гарантія. */}
      <InfoNote>
        <strong>Порожній перелік не означає, що все чисто.</strong> Скоринг ловить{" "}
        <strong>сплески</strong> в межах вікна, тож той, хто заводить один акаунт на тиждень із
        різних адрес, не дає сплеску ніде й сюди не потрапляє. Так само він не бачить
        мультиакаунтингу з різних мереж (мобільний інтернет, VPN, два провайдери) і має стелю
        охоплення адрес за прохід. Ширше вікно тут не допомагає — воно лише розмиває справжні
        сплески у фон.
      </InfoNote>
    </div>
  );
}
