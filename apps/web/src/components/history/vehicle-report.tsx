import {
  AlertTriangleIcon,
  CarIcon,
  CheckCircle2Icon,
  HelpCircleIcon,
  InfoIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  ShieldQuestionIcon,
  TrashIcon,
} from "lucide-react";

import { AuctionReport } from "@/components/history/auction-report";
import type { VehicleReportRead } from "@/lib/api/types";
import {
  actionGroupLabel,
  actionName,
  attributeRows,
  formatRegistryDate,
  freshnessText,
  hasRegistryData,
  mismatchSummary,
  MISSING_DATA_NOTE,
  ownerChangesText,
  SCRAPPED_NOTE,
  statusText,
  wantedText,
  type VehicleReportTone,
} from "@/lib/listings/vehicle-report";

/**
 * «Дані про авто» — що реєстр МВС знає про VIN із цього оголошення.
 *
 * ## 🔴 Чому блок не зникає при `no_vin` і `not_found`
 *
 * Дослівно та сама засада, що в `price-benchmark.tsx` («Чому блок не зникає
 * при `unknown`»), і тут вона важить більше: порожній стан — це **головний**
 * стан. VIN є лише у 29,3 % оголошень про авто, з них валідних 87,4 %, з них
 * у реєстрі 78,9 % — хоч один запис має приблизно кожне п'яте. Чотири з п'яти
 * людей побачать саме «даних немає». Сховати блок означало б сказати «з авто
 * все гаразд» мовчанням — найгірша з можливих неправд у цій панелі.
 *
 * ## 🔴 Чому `not_found` намальовано нейтральним, а не зеленим
 *
 * `not_found` означає рівно одне: після 2021 року авто не перереєстровували.
 * Зелений колір, галочка чи слово «чисте» тут були б брехнею — реєстр просто
 * не знає, що було раніше. Зеленим у цій панелі світиться лише `not_wanted`
 * (а це справжня перевірка за справжнім знімком) і сам факт знахідки записів.
 *
 * ## Порядок блоків — від найсильнішого сигналу
 *
 * Розшук → вибракування → звірка атрибутів → дії → аукціони → свіжість. Перші
 * два — сигнали, заради яких панель узагалі має сенс, і вони не ховаються ні в
 * списку дій, ні під згортанням.
 *
 * ## Чому аукціонний блок усередині цієї панелі, а не окремою секцією
 *
 * Він відповідає на те саме питання («що це за авто і що з ним було»), просто
 * з іншого джерела, і питання про VIN у них спільне. Окрема секція означала б
 * два заголовки «VIN продавець не вказав» поруч — тобто той самий стан,
 * названий двічі. Тому стан звіту стоїть зверху один раз, а аукціонний блок
 * (`components/history/auction-report.tsx`) іде підрозділом і говорить лише
 * про своє джерело.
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

const STATUS_ICONS: Record<VehicleReportRead["status"], typeof CarIcon> = {
  no_vin: HelpCircleIcon,
  invalid_vin: AlertTriangleIcon,
  not_a_vehicle: InfoIcon,
  not_found: HelpCircleIcon,
  found: CheckCircle2Icon,
};

export function VehicleReport({ report }: { report: VehicleReportRead }) {
  const status = statusText(report.status);
  const StatusIcon = STATUS_ICONS[report.status];
  const wanted = wantedText(report.wanted);
  const WantedIcon = WANTED_ICONS[report.wanted];
  const wantedTone = TONE_STYLES[wanted.tone];
  const rows = hasRegistryData(report) ? attributeRows(report) : [];
  const mismatches = mismatchSummary(rows);
  const owners = ownerChangesText(report.owner_changes_since_2021);
  const freshness = freshnessText(report);

  return (
    <section
      aria-labelledby="vehicle-report-heading"
      className="space-y-3 rounded-xl border px-4 py-3 text-sm"
      data-testid="vehicle-report"
      data-status={report.status}
      data-wanted={report.wanted}
    >
      <h2 id="vehicle-report-heading" className="flex items-center gap-2 font-medium">
        <CarIcon aria-hidden className="size-4 shrink-0" />
        Дані про авто
      </h2>

      {/*
        Стан звіту — перший рядок і для `found`, і для чотирьох станів «даних
        немає». Кожен із них — названа відповідь, тому текст тут завжди є.
      */}
      <div>
        <p className={`flex items-center gap-2 font-medium ${TONE_STYLES[status.tone].headline}`}>
          <StatusIcon aria-hidden className="size-4 shrink-0" />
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
        станом, а не в кінці списку. `unknown` тут свій текст і свій сірий тон:
        зрівняти його з `not_wanted` означало б дати обіцянку, якої ми не
        давали.
      */}
      <div className={`rounded-lg border px-3 py-2 ${wantedTone.box}`}>
        <p className={`flex items-center gap-2 font-medium ${wantedTone.headline}`}>
          <WantedIcon aria-hidden className="size-4 shrink-0" />
          {wanted.headline}
        </p>
        <p className="text-muted-foreground mt-1 leading-relaxed">{wanted.body}</p>
      </div>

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
        bidfax). 🔴 Не зникає в жодному стані, і його порожнеча — найслабша в
        панелі: сховище наповнюється поштучно, тож «лота немає» не означає
        нічого. Фото в ньому немає взагалі — лише текст і посилання.
      */}
      <AuctionReport report={report.auction} />

      {/*
        🔴 Критерій 6: панель чесно каже, чого в ній немає. Прочерків під
        пробігом і ДТП немає навмисно — порожнє поле прочиталося б як «ще
        вантажиться», а полів під них у контракті не заведено взагалі.
      */}
      <p className="text-muted-foreground border-t pt-3 text-xs leading-relaxed">
        {MISSING_DATA_NOTE}
      </p>

      {/*
        Свіжість і атрибуція. Текст атрибуції береться з відповіді дослівно —
        цього вимагає CC BY 4.0, і вигадувати своє формулювання не можна.
      */}
      <div className="text-muted-foreground space-y-1 text-xs leading-relaxed">
        {freshness.map((line) => (
          <p key={line}>{line}</p>
        ))}
        <p>{report.attribution}</p>
      </div>
    </section>
  );
}
