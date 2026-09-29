import { ExternalLinkIcon, GavelIcon, ShieldAlertIcon } from "lucide-react";

import { InfoHint } from "@/components/ui/tooltip";
import type { AuctionReportRead } from "@/lib/api/types";
import {
  AUCTION_SNAPSHOT_HEADING,
  AUCTION_SNAPSHOT_HINT_LABEL,
  AUCTION_SNAPSHOT_NOTE,
  auctionStatusText,
  lotFreshnessText,
  lotRows,
  lotTitle,
  LOT_LINK_LABEL,
  shouldShowAuctionBlock,
  type AuctionTone,
} from "@/lib/listings/auction-report";

/**
 * Аукціонний блок панелі «Дані про авто»: чи бачив це авто аукціон США.
 *
 * ## 🔴 Жодного зображення в розмітці
 *
 * Ні `<img>`, ні фону, ні плейсхолдера, ні рамки «фото недоступні». Фото
 * аукціонних лотів ми не зберігаємо взагалі (рішення власника продукту,
 * записане в `apps/api/app/models/auction_lot.py`) — це не «тимчасово немає»,
 * тож і місця під них у розкладці немає. Порожня рамка сказала б, що щось
 * зламалося; підпис «фото недоступні» пообіцяв би, що колись вони з'являться.
 *
 * Наслідок для розкладки прямий: **блок — це текст і посилання**, і вся його
 * цінність тримається на тому, наскільки зрозуміло викладені дані й наскільки
 * очевидно, куди веде посилання. Тому посилання тут — не дрібний рядок у
 * кутку, а окремий видимий елемент із підписом, який називає і сайт, і те, що
 * там побачать.
 *
 * ## 🔴 Чому блок таки зникає при `no_data`
 *
 * Раніше тут стояло протилежне — «блок не зникає», з тієї ж причини, що й у
 * `vehicle-report.tsx`: мовчазне зникнення читалося б як «з авто все гаразд».
 * Причина нікуди не поділася, а от висновок переглянуто (рішення власника
 * продукту, задача #974): **лота немає → про аукціони не згадуємо взагалі**.
 *
 * Чому це не стало тим самим мовчазним «усе гаразд»: панель «Дані про авто»,
 * усередині якої цей блок і живе, каже це за нього. У порожньому стані вона
 * згортається в один рядок (`collapsedText`), який прямо називає аукціони серед
 * того, чого перевірити не вдалося. Одне речення замість трьох абзаців про ту
 * саму відсутність.
 *
 * ⚠️ **Під `found` такого рядка більше немає.** Донедавна цю половину закривав
 * `MISSING_DATA_NOTE` («аукціонний блок, якщо він є на цій сторінці, показує
 * пробіг лише тих авто, які ми встигли внести»); власник продукту його зняв
 * (задача #1055). Тобто в стані `found` зниклий `no_data` тепер не супроводжує
 * жоден текст. Це лишається рішенням власника продукту, а не недоглядом, але
 * покриття тут слабше, ніж було: у `found` людина бачила записи реєстру й не
 * побачить жодної згадки, що аукціони ми теж дивилися. Якщо це вирішать
 * закрити, місце для рядка — тут, поряд із блоком, а не в
 * `lib/listings/vehicle-report.ts`: це твердження про аукціони.
 *
 * ⚠️ Прямий наслідок: **цей блок не можна вставляти поза панеллю «Дані про
 * авто»**. Сам по собі, без сусіднього рядка, зниклий `no_data` — це рівно та
 * обіцянка, якої тут заборонено давати. Умова живе в
 * `shouldShowAuctionBlock`, а тексти `no_data` і `no_vin` лишилися в
 * `lib/listings/auction-report.ts` під своїми тестами саме на цей випадок.
 *
 * ## Чому `found` намальовано бурштиновим, а не зеленим
 *
 * Знайдений аукціонний лот — це не добра новина й не погана: це факт, який
 * покупець мусить побачити й врахувати. Зелений сказав би «перевірку
 * пройдено», червоний — «авто розбите», а лот означає лише те, що авто
 * продавали на аукціоні (найчастіше — після страхового випадку), і що з ним
 * **зараз**, лот не каже.
 *
 * ## Звідки текст
 *
 * З `lib/listings/auction-report.ts`, а не звідси: кожне формулювання — це
 * твердження про чуже авто, і кожне під юніт-тестом
 * (`test/auction-report.test.ts`). Тут лишається розкладка.
 */

interface ToneStyle {
  headline: string;
  box: string;
}

/** `Record<AuctionTone, …>` — новий тон має ламати збірку, а не мовчати. */
const TONE_STYLES: Record<AuctionTone, ToneStyle> = {
  alert: { headline: "text-red-600 dark:text-red-400", box: "border-red-500/40 bg-red-500/5" },
  warn: {
    headline: "text-amber-600 dark:text-amber-400",
    box: "border-amber-500/40 bg-amber-500/5",
  },
  ok: {
    headline: "text-emerald-600 dark:text-emerald-400",
    box: "border-emerald-500/40 bg-emerald-500/5",
  },
  neutral: { headline: "text-foreground", box: "border-border bg-muted/30" },
};

export function AuctionReport({ report }: { report: AuctionReportRead }) {
  // 🔴 Лота немає — блоку немає. Без пояснень і без порожнього заголовка:
  // причина — у докстрінгу вище й у `shouldShowAuctionBlock`.
  if (!shouldShowAuctionBlock(report)) {
    return null;
  }

  const status = auctionStatusText(report.status);
  const tone = TONE_STYLES[status.tone];
  const lots = report.lots ?? [];

  return (
    <div
      className="space-y-3 border-t pt-3"
      data-testid="auction-report"
      data-status={report.status}
    >
      <h3 className="flex items-center gap-2 font-medium">
        <GavelIcon aria-hidden className="size-4 shrink-0" />
        Аукціони США
      </h3>

      {/*
        Стан. Сюди доходить лише `found`, тож значок один — `no_vin` і
        `no_data` до розкладки більше не потрапляють.
      */}
      <div>
        <p className={`flex items-center gap-2 font-medium ${tone.headline}`}>
          <ShieldAlertIcon aria-hidden className="size-4 shrink-0" />
          {status.headline}
        </p>
        <p className="text-muted-foreground mt-1.5 leading-relaxed">{status.body}</p>
      </div>

      {/*
        Лоти — усі, від найсвіжішого продажу. Кілька лотів означає, що авто
        продавали не раз, і саме ця послідовність і є аукціонною історією.
      */}
      {lots.length > 0 ? (
        <ol className="space-y-3">
          {lots.map((lot) => {
            const rows = lotRows(lot);
            return (
              <li
                key={lot.source_url}
                className={`rounded-lg border px-3 py-2 ${TONE_STYLES.warn.box}`}
                data-testid="auction-lot"
              >
                <p className="font-medium">{lotTitle(lot)}</p>

                {rows.length > 0 ? (
                  <dl className="mt-2 space-y-1.5">
                    {rows.map((row) => (
                      <div
                        key={row.label}
                        className="grid grid-cols-1 gap-x-3 sm:grid-cols-[10rem_1fr]"
                      >
                        <dt className="text-muted-foreground">{row.label}</dt>
                        <dd>{row.value}</dd>
                      </div>
                    ))}
                  </dl>
                ) : null}

                {/*
                  🔴 Єдиний шлях користувача до деталей і фото — тому окремим
                  видимим елементом, а не дрібним рядком, і з підписом, який
                  називає і сайт, і те, що там побачать. Адреса береться з
                  відповіді **як є**: збирати її з частин не можна — в ній є
                  номер лоту й слаг, які з VIN не виводяться (§2.5.8 п. 3), а
                  сконструйоване посилання вже приводило на загальний каталог
                  замість авто.
                */}
                <p className="mt-2">
                  <a
                    href={lot.source_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 font-medium underline underline-offset-4"
                  >
                    <ExternalLinkIcon aria-hidden className="size-3.5 shrink-0" />
                    {LOT_LINK_LABEL}
                  </a>
                </p>

                <p className="text-muted-foreground mt-1.5 text-xs leading-relaxed">
                  {lotFreshnessText(lot)}
                </p>
              </li>
            );
          })}
        </ol>
      ) : null}

      {/*
        ⚠️ Аукціонні дані — стан на дату продажу, а не сьогоднішній. Абзац пішов
        за підказку, але заголовок на екрані лишився таким, що попереджає сам:
        «Дані — на дату продажу лоту» вже каже головне, навіть якщо підказку не
        відкрити. Атрибуція тут доречна завжди — блок доходить сюди лише тоді,
        коли справді показав дані джерела.
      */}
      <div className="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs">
        {lots.length > 0 ? (
          <span className="inline-flex items-center gap-1.5">
            {AUCTION_SNAPSHOT_HEADING}
            <InfoHint label={AUCTION_SNAPSHOT_HINT_LABEL}>{AUCTION_SNAPSHOT_NOTE}</InfoHint>
          </span>
        ) : null}
        <span>{report.attribution}</span>
      </div>
    </div>
  );
}
