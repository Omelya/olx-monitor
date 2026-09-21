import {
  CarIcon,
  CheckCircle2Icon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  ShieldQuestionIcon,
  TrashIcon,
} from "lucide-react";

import { AuctionReport } from "@/components/history/auction-report";
import { InfoHint } from "@/components/ui/tooltip";
import type { VehicleReportRead } from "@/lib/api/types";
import {
  actionGroupLabel,
  actionName,
  attributeRows,
  collapsedText,
  formatRegistryDate,
  FRESHNESS_HEADING,
  FRESHNESS_HINT_LABEL,
  freshnessText,
  hasRegistryData,
  mismatchSummary,
  MISSING_DATA_HEADING,
  MISSING_DATA_HINT_LABEL,
  MISSING_DATA_NOTE,
  ownerChangesText,
  SCRAPPED_NOTE,
  shouldShowAttribution,
  shouldShowFullPanel,
  statusText,
  WANTED_UNKNOWN_LINE,
  wantedText,
  type VehicleReportTone,
} from "@/lib/listings/vehicle-report";

/**
 * «Дані про авто» — що реєстр МВС знає про VIN із цього оголошення.
 *
 * ## 🔴 Чому порожній стан — це один рядок, а не три врізки
 *
 * Засада з `price-benchmark.tsx` («Чому блок не зникає при `unknown`»)
 * лишається в силі: мовчазне зникнення читалося б як «з авто все гаразд», а
 * порожній стан тут — **головний** (VIN є лише у 29,3 % оголошень про авто, і
 * хоч один запис у реєстрі має приблизно кожне п'яте). Порожнеча мусить
 * лишитися названою відповіддю.
 *
 * ⚠️ Переглянуто інше — **скільки місця** ця відповідь займає (рішення
 * власника продукту, задача #974). Раніше на порожньому стані панель малювала
 * три врізки поспіль: стан звіту, розшук і аукціони, кожна з власними двома
 * абзацами про ту саму відсутність, а під ними ще `MISSING_DATA_NOTE`,
 * свіжість і атрибуцію — пів екрана пояснень того, чого не сталося. Тепер у
 * цьому випадку лишається один рядок (`collapsedText`), який називає і що
 * сталося, і чим це обернулося, а блоки, яким нема чого сказати, зникають.
 *
 * Рішення «розгортати чи ні» належить `shouldShowFullPanel`, а не цьому місцю:
 * тут — тільки розкладка.
 *
 * ## 🔴 Чому `not_found` намальовано нейтральним, а не зеленим
 *
 * `not_found` означає рівно одне: після 2021 року авто не перереєстровували.
 * Зелений колір, галочка чи слово «чисте» тут були б брехнею — реєстр просто
 * не знає, що було раніше. Зеленим у цій панелі світиться лише `not_wanted`
 * (а це справжня перевірка за справжнім знімком) і сам факт знахідки записів.
 * Згорнутий рядок теж не має тону: він завжди нейтральний.
 *
 * ## 🔴 Чому атрибуція зникає разом із даними
 *
 * CC BY 4.0 вимагає атрибуцію до **показаних** даних. Під згорнутим рядком на
 * екрані немає жодного значення з реєстру, тож підпис «Дані реєстру МВС
 * України (CC BY 4.0)» там ліцензії не виконує — він лише створює враження,
 * ніби реєстр щось відповів. Умова — у `shouldShowAttribution`.
 *
 * ## Порядок блоків — від найсильнішого сигналу
 *
 * Розшук → вибракування → звірка атрибутів → дії → аукціони → джерело. Перші
 * два — сигнали, заради яких панель узагалі має сенс, і вони не ховаються ні в
 * списку дій, ні під згортанням.
 *
 * ## Що пішло за підказку, а що лишилося на екрані
 *
 * Довгі пояснення (`MISSING_DATA_NOTE`, тексти про свіжість) — за `InfoHint`
 * біля власного заголовка. На екрані лишається рядок, який щось стверджує сам
 * («Чого в цій панелі немає»), а сам абзац — на вимогу. Підказка відкривається
 * і на hover, і на тап, і з клавіатури: чому саме так — у докстрінгу
 * `components/ui/tooltip.tsx`.
 *
 * ⚠️ Врізка розшуку за підказку **не ховається** й не сховається: це
 * найсильніший сигнал панелі, і людина, яка його не відкрила, мусить його
 * побачити. Скорочується лише `unknown` — і лише до рядка, не до нуля.
 *
 * ## Чому аукціонний блок усередині цієї панелі, а не окремою секцією
 *
 * Він відповідає на те саме питання («що це за авто і що з ним було»), просто
 * з іншого джерела, і питання про VIN у них спільне. Окрема секція означала б
 * два заголовки про відсутній VIN поруч — той самий стан, названий двічі.
 *
 * ## Звідки текст
 *
 * З `lib/listings/vehicle-report.ts`, а не звідси: кожне формулювання тут —
 * твердження про чуже авто, і кожне має бути під юніт-тестом (`test/
 * vehicle-report.test.ts`). Тут лишається сама розкладка.
 */

interface ToneStyle {
  /** Колір заголовка блока. */
  headline: string;
  /** Рамка й фон урізки. */
  box: string;
}

/**
 * `Record<VehicleReportTone, …>` навмисно: новий тон має ламати збірку тут, а
 * не мовчки провалюватися в `default` і намалювати «в розшуку» сірим.
 */
const TONE_STYLES: Record<VehicleReportTone, ToneStyle> = {
  alert: {
    headline: "text-red-600 dark:text-red-400",
    box: "border-red-500/40 bg-red-500/5",
  },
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

/** Значок вердикту розшуку — теж повним `Record`, із тієї ж причини. */
const WANTED_ICONS: Record<VehicleReportRead["wanted"], typeof ShieldCheckIcon> = {
  wanted: ShieldAlertIcon,
  not_wanted: ShieldCheckIcon,
  unknown: ShieldQuestionIcon,
};

/**
 * Обгортка секції — спільна для обох станів панелі.
 *
 * `data-status` і `data-wanted` лишаються на місці й у згорнутому вигляді:
 * e2e-тести й скріншотери шукають панель саме за ними, а головне — згорнутий
 * стан **теж стан**, і знати, який саме, ззовні має бути видно.
 */
function VehicleReportSection({
  report,
  collapsed,
  children,
}: {
  report: VehicleReportRead;
  collapsed: boolean;
  children: React.ReactNode;
}) {
  return (
    <section
      aria-labelledby="vehicle-report-heading"
      className="space-y-3 rounded-xl border px-4 py-3 text-sm"
      data-testid="vehicle-report"
      data-status={report.status}
      data-wanted={report.wanted}
      data-collapsed={collapsed ? "true" : undefined}
    >
      <h2 id="vehicle-report-heading" className="flex items-center gap-2 font-medium">
        <CarIcon aria-hidden className="size-4 shrink-0" />
        Дані про авто
      </h2>
      {children}
    </section>
  );
}

export function VehicleReport({ report }: { report: VehicleReportRead }) {
  /*
    🔴 Чотири стани з п'яти — один рядок і нічого більше. Ні врізки розшуку
    («перевіряти не було за чим» — це вже сказано), ні аукціонного блоку, ні
    `MISSING_DATA_NOTE`, ні свіжості, ні атрибуції: під ними немає жодного
    показаного значення, а отже нема чого датувати й нема чого атрибутувати.
  */
  if (!shouldShowFullPanel(report)) {
    return (
      <VehicleReportSection report={report} collapsed>
        <p className="text-muted-foreground leading-relaxed" data-testid="vehicle-report-collapsed">
          {collapsedText(report.status)}
        </p>
      </VehicleReportSection>
    );
  }

  const status = statusText(report.status);
  const wanted = wantedText(report.wanted);
  const WantedIcon = WANTED_ICONS[report.wanted];
  const wantedTone = TONE_STYLES[wanted.tone];
  const rows = hasRegistryData(report) ? attributeRows(report) : [];
  const mismatches = mismatchSummary(rows);
  const owners = ownerChangesText(report.owner_changes_since_2021);
  const freshness = freshnessText(report);

  return (
    <VehicleReportSection report={report} collapsed={false}>
      {/*
        Стан звіту. У розгорнутій панелі він завжди `found`, тож значок один —
        решта чотирьох станів сюди вже не доходить.
      */}
      <div>
        <p className={`flex items-center gap-2 font-medium ${TONE_STYLES[status.tone].headline}`}>
          <CheckCircle2Icon aria-hidden className="size-4 shrink-0" />
          {status.headline}
        </p>
        <p className="text-muted-foreground mt-1.5 leading-relaxed">{status.body}</p>
        {report.vin ? (
          <p className="text-muted-foreground mt-1.5 font-mono text-xs break-all">
            VIN {report.vin}
          </p>
        ) : null}
      </div>

      {/*
        🔴 Розшук — найсильніший сигнал усієї панелі, тому він іде одразу під
        станом, а не в кінці списку, і за підказку не ховається.

        ⚠️ `unknown` тут — один рядок замість врізки: коли решта даних реєстру
        поряд є, пів екрана під «ми не перевіряли» забирає місце в того, що ми
        таки перевірили. Твердження від цього не слабшає — воно те саме, і
        зрівняти його з `not_wanted` так само не можна.
      */}
      {report.wanted === "unknown" ? (
        <p className="text-muted-foreground flex items-start gap-2 leading-relaxed">
          <ShieldQuestionIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
          {WANTED_UNKNOWN_LINE}
        </p>
      ) : (
        <div className={`rounded-lg border px-3 py-2 ${wantedTone.box}`}>
          <p className={`flex items-center gap-2 font-medium ${wantedTone.headline}`}>
            <WantedIcon aria-hidden className="size-4 shrink-0" />
            {wanted.headline}
          </p>
          <p className="text-muted-foreground mt-1 leading-relaxed">{wanted.body}</p>
        </div>
      )}

      {/* ⚠️ Вибракування — другий за силою негативний сигнал, окремою врізкою. */}
      {report.scrapped ? (
        <div className={`rounded-lg border px-3 py-2 ${TONE_STYLES.alert.box}`}>
          <p className={`flex items-center gap-2 font-medium ${TONE_STYLES.alert.headline}`}>
            <TrashIcon aria-hidden className="size-4 shrink-0" />
            Знято з обліку через вибракування
          </p>
          <p className="text-muted-foreground mt-1 leading-relaxed">{SCRAPPED_NOTE}</p>
        </div>
      ) : null}

      {rows.length > 0 ? (
        <div>
          <h3 className="font-medium">Оголошення проти реєстру</h3>
          {mismatches === null ? null : (
            <p className="mt-1 leading-relaxed text-amber-600 dark:text-amber-400">{mismatches}</p>
          )}
          {/*
            Два стовпці поруч — уся цінність фічі саме в тому, що розбіжність
            видно, не гортаючи. Підпис колонки повторюється в кожному рядку на
            вузькому екрані через `sm:` — на телефоні пара «реєстр / оголошення»
            лягає одна під одну.
          */}
          <dl className="mt-2 space-y-1.5">
            <div className="text-muted-foreground hidden text-xs sm:grid sm:grid-cols-[8rem_1fr_1fr] sm:gap-x-3">
              <span />
              <span>Реєстр МВС</span>
              <span>Оголошення</span>
            </div>
            {rows.map((row) => (
              <div
                key={row.key}
                data-mismatch={row.mismatch ? "true" : undefined}
                className="grid grid-cols-1 gap-x-3 sm:grid-cols-[8rem_1fr_1fr]"
              >
                <dt className="text-muted-foreground">{row.label}</dt>
                <dd
                  className={
                    row.mismatch ? "font-medium text-amber-600 dark:text-amber-400" : undefined
                  }
                >
                  <span className="text-muted-foreground text-xs sm:hidden">реєстр: </span>
                  {row.registry ?? "—"}
                </dd>
                <dd
                  className={
                    row.mismatch ? "font-medium text-amber-600 dark:text-amber-400" : undefined
                  }
                >
                  <span className="text-muted-foreground text-xs sm:hidden">оголошення: </span>
                  {row.listing ?? "—"}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      ) : null}

      {report.registry_actions !== undefined && report.registry_actions.length > 0 ? (
        <div>
          <h3 className="font-medium">Реєстраційні дії з 2021 року</h3>
          {owners === null ? null : (
            <p className="text-muted-foreground mt-1 leading-relaxed">{owners}</p>
          )}
          <ol className="mt-2 space-y-1.5">
            {report.registry_actions.map((action, index) => {
              const group = actionGroupLabel(action.group);
              return (
                <li
                  key={`${action.registered_on}-${action.oper_code}-${index}`}
                  className="flex flex-wrap items-baseline gap-x-2 leading-relaxed"
                >
                  <span className="text-muted-foreground shrink-0 tabular-nums">
                    {formatRegistryDate(action.registered_on)}
                  </span>
                  <span>{actionName(action)}</span>
                  {group === null ? null : (
                    <span className="bg-muted text-muted-foreground rounded px-1.5 py-0.5 text-xs">
                      {group}
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
        </div>
      ) : null}

      {/*
        Аукціонний блок — те саме авто з іншого джерела (Copart/IAAI через
        bidfax). 🔴 Зникає цілком, коли лоту немає: прямий наказ власника
        продукту (#974). Чому це не стає мовчазним «усе гаразд» — у докстрінгу
        `shouldShowAuctionBlock` у `lib/listings/auction-report.ts`.
      */}
      <AuctionReport report={report.auction} />

      {/*
        🔴 Критерій 6: панель чесно каже, чого в ній немає — але тепер рядком, а
        не абзацом. Заголовок лишається на екрані, пояснення — за підказкою.
        Прочерків під пробігом і ДТП немає навмисно: порожнє поле прочиталося б
        як «ще вантажиться», а полів під них у контракті не заведено взагалі.
      */}
      <div className="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t pt-3 text-xs">
        <span className="inline-flex items-center gap-1.5">
          {MISSING_DATA_HEADING}
          <InfoHint label={MISSING_DATA_HINT_LABEL}>{MISSING_DATA_NOTE}</InfoHint>
        </span>

        {/*
          Свіжість і атрибуція — тільки там, де реєстр справді щось показав.
          Текст атрибуції береться з відповіді дослівно: цього вимагає CC BY
          4.0, і вигадувати своє формулювання не можна.
        */}
        {freshness.length > 0 ? (
          <span className="inline-flex items-center gap-1.5">
            {FRESHNESS_HEADING}
            <InfoHint label={FRESHNESS_HINT_LABEL}>
              <span className="block space-y-1">
                {freshness.map((line) => (
                  <span key={line} className="block">
                    {line}
                  </span>
                ))}
              </span>
            </InfoHint>
          </span>
        ) : null}

        {shouldShowAttribution(report) ? <span>{report.attribution}</span> : null}
      </div>
    </VehicleReportSection>
  );
}
