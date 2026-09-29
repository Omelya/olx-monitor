import {
  CarIcon,
  CheckCircle2Icon,
  ChevronDownIcon,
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
  collapsedSummary,
  collapsedText,
  formatRegistryDate,
  FRESHNESS_HEADING,
  FRESHNESS_HINT_LABEL,
  freshnessText,
  hasRegistryData,
  mismatchSummary,
  ownerChangesText,
  SCRAPPED_NOTE,
  shouldPinCollapsedSignal,
  shouldRenderPanel,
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
 * ## 🔴 Три різні «не показувати» — і жодне з них не вирішується тут
 *
 * 1. **Панелі немає взагалі** — `shouldRenderPanel`. Рівно один стан:
 *    `not_a_vehicle` (рішення власника продукту, задача #1055). Під оголошенням
 *    про квартиру звірка з реєстром транспортних засобів нікого не обманює —
 *    питання просто не стоїть, — тож рядок про неї лише повідомляв людині нашу
 *    внутрішню класифікацію.
 * 2. **Панель є, але в ній один рядок** — `shouldShowFullPanel`. `no_vin`,
 *    `invalid_vin`, `not_found`: авто є, реєстр не мав що сказати. Тут
 *    зникнення було б брехнею («із авто все гаразд»), тому лишається названа
 *    відповідь — одне речення `collapsedText` (задача #974).
 * 3. **Вміст є, але складений** — `<details>` нижче, стан `found` (задача
 *    #1055). Людина розгортає сама; що при цьому **не** ховається — див.
 *    наступний абзац.
 *
 * ⚠️ Різницю між 1 і 2 порушити найлегше, і вона найдорожча: «панелі немає» під
 * авто-оголошенням прочиталося б як «перевірили, усе гаразд». Саме тому обидві
 * умови — у `lib/listings/vehicle-report.ts` під юніт-тестом, а не в цьому JSX.
 *
 * ## 🔴 Що не ховається за згортання
 *
 * Розшук (`wanted === "wanted"`) і вибракування (`scrapped`) лишаються видимими
 * у згорнутому заголовку — умова в `shouldPinCollapsedSignal`. Сховати «цей VIN
 * є в реєстрі розшуку» під клік означає сховати рівно те, заради чого фіча
 * існує: людина, яка не клацнула, купить крадене авто, а ми знали й промовчали.
 * Решта (звірка, дії, аукціон, свіжість) ховається — це довідка, а не сигнал.
 *
 * ⚠️ **Атрибуція теж поза згортанням, і це ліцензія, а не смак.** Підпис
 * покриває два набори — МВС і реєстр розшуку Національної поліції, — а вердикт
 * розшуку в згорнутому стані на екрані є. Показані дані без атрибуції — це
 * порушення CC BY 4.0, тому підпис малюється поза `<details>`. Докладніше — у
 * `shouldShowAttribution`.
 *
 * ## Чому `<details>`, а не React-стейт
 *
 * Сторінка історії (`app/(app)/history/[listingId]/page.tsx`) серверна, і весь
 * її склад — серверні компоненти. `useState` тут зробив би цю панель єдиним
 * клієнтським острівцем на сторінці, задля згортання, яке браузер умі́є сам:
 * `<details>` дає і клавіатуру, і `aria-expanded`, і роботу без JS. Радіус
 * охоплення правки — нуль кілобайт у бандлі.
 *
 * ## 🔴 Чому `not_found` намальовано нейтральним, а не зеленим
 *
 * `not_found` означає рівно одне: після 2021 року авто не перереєстровували.
 * Зелений колір, галочка чи слово «чисте» тут були б брехнею — реєстр просто
 * не знає, що було раніше. Зеленим у цій панелі світиться лише `not_wanted`
 * (а це справжня перевірка за справжнім знімком) і сам факт знахідки записів.
 * Згорнутий рядок теж не має тону: він завжди нейтральний.
 *
 * ## Порядок блоків — від найсильнішого сигналу
 *
 * Розшук → вибракування → звірка атрибутів → дії → аукціони → джерело. Перші
 * два — сигнали, заради яких панель узагалі має сенс, і вони не ховаються ні в
 * списку дій, ні під згортанням.
 *
 * ## Що пішло за підказку, а що лишилося на екрані
 *
 * Довгий текст про свіжість — за `InfoHint` біля власного заголовка; на екрані
 * лишається рядок, який щось стверджує сам («Джерело даних»). Підказка
 * відкривається і на hover, і на тап, і з клавіатури: чому саме так — у
 * докстрінгу `components/ui/tooltip.tsx`.
 *
 * ⚠️ Рядка «Чого в цій панелі немає» тут більше немає (задача #1055): що в
 * наборі МВС немає колонки пробігу — це факт про наше джерело, а не про авто
 * людини, і в панелі він забирав увагу в відповіді.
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
 *
 * ⚠️ `data-collapsed` — про стан **даних**, а не про `<details>`: він стоїть
 * там, де панель зводиться до одного рядка `collapsedText`, і не стоїть під
 * `found`, хоч вміст `found` теж починається складеним. Розрізняти це ззовні
 * обов'язково: «показувати нема чого» і «є що показати, але не розгорнуто» —
 * різні речі, і тест, який їх зрівняє, зеленітиме на поломці. Розгорнуто чи ні
 * сам `<details>`, видно з його власного `open`.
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

/** Врізка розшуку — виноситься, бо в згорнутому стані малюється з `<summary>`. */
function WantedBlock({ report }: { report: VehicleReportRead }) {
  const wanted = wantedText(report.wanted);
  const WantedIcon = WANTED_ICONS[report.wanted];
  const tone = TONE_STYLES[wanted.tone];
  return (
    <div className={`rounded-lg border px-3 py-2 ${tone.box}`} data-testid="vehicle-report-wanted">
      <p className={`flex items-center gap-2 font-medium ${tone.headline}`}>
        <WantedIcon aria-hidden className="size-4 shrink-0" />
        {wanted.headline}
      </p>
      <p className="text-muted-foreground mt-1 leading-relaxed">{wanted.body}</p>
    </div>
  );
}

/** ⚠️ Вибракування — другий за силою негативний сигнал, і теж не ховається. */
function ScrappedBlock() {
  return (
    <div
      className={`rounded-lg border px-3 py-2 ${TONE_STYLES.alert.box}`}
      data-testid="vehicle-report-scrapped"
    >
      <p className={`flex items-center gap-2 font-medium ${TONE_STYLES.alert.headline}`}>
        <TrashIcon aria-hidden className="size-4 shrink-0" />
        Знято з обліку через вибракування
      </p>
      <p className="text-muted-foreground mt-1 leading-relaxed">{SCRAPPED_NOTE}</p>
    </div>
  );
}

export function VehicleReport({ report }: { report: VehicleReportRead }) {
  /*
    🔴 `not_a_vehicle` — панелі немає взагалі (задача #1055). Умова живе в
    `shouldRenderPanel`, а не тут: різниця між «питання не стоїть» і «реєстр не
    відповів» — рішення про те, що людина побачить про чуже авто, і воно мусить
    бути під юніт-тестом.
  */
  if (!shouldRenderPanel(report)) {
    return null;
  }

  /*
    🔴 Реєстр не відповів — один рядок і нічого більше. Ні врізки розшуку
    («перевіряти не було за чим» — це вже сказано), ні аукціонного блоку, ні
    свіжості, ні атрибуції: під ними немає жодного показаного значення, а отже
    нема чого датувати й нема чого атрибутувати.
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
  const rows = hasRegistryData(report) ? attributeRows(report) : [];
  const mismatches = mismatchSummary(rows);
  const owners = ownerChangesText(report.owner_changes_since_2021);
  const freshness = freshnessText(report);
  const actions = report.registry_actions ?? [];
  const pinned = shouldPinCollapsedSignal(report);
  const summary = collapsedSummary(
    rows.filter((row) => row.mismatch).length,
    rows.length,
    actions.length,
  );

  return (
    <VehicleReportSection report={report} collapsed={false}>
      {/*
        🔴 `<details>` без `open`: вміст складений за замовчуванням (задача
        #1055). У `<summary>` лишається стільки, щоб людина розуміла, чи варто
        розгортати, — стан звіту, пришпилені сигнали й перелік того, що
        всередині. Про те, чому саме `<details>`, а не `useState`, — у докстрінгу
        модуля.
      */}
      <details className="group" data-testid="vehicle-report-details">
        {/*
          `list-none` + `[&::-webkit-details-marker]:hidden` — рідний трикутник
          прибрано на користь власної стрілки: рідний вирівнюється по першому
          рядку й із двоповерховим заголовком, який тут є, роз'їжджається.
          `cursor-pointer` — бо вся смуга клікабельна, і це має бути видно.
        */}
        <summary className="focus-visible:ring-ring flex cursor-pointer list-none items-start gap-2 rounded-lg focus-visible:ring-3 focus-visible:outline-none [&::-webkit-details-marker]:hidden">
          <div className="min-w-0 flex-1 space-y-3">
            {/*
              Стан звіту. У розгорнутій панелі він завжди `found`, тож значок
              один — решта станів сюди вже не доходить.
            */}
            <div>
              <p
                className={`flex items-center gap-2 font-medium ${TONE_STYLES[status.tone].headline}`}
              >
                <CheckCircle2Icon aria-hidden className="size-4 shrink-0" />
                {status.headline}
              </p>
              {report.vin ? (
                <p className="text-muted-foreground mt-1.5 font-mono text-xs break-all">
                  VIN {report.vin}
                </p>
              ) : null}
              {/*
                Що саме всередині — числами, а не назвами блоків: «2
                розбіжності» каже, чи варто клацати, «звірка й дії» — ні.
                Зникає в розгорнутому стані: там усе це вже на екрані.
              */}
              {summary === null ? null : (
                <p
                  className="text-muted-foreground mt-1.5 text-xs group-open:hidden"
                  data-testid="vehicle-report-summary"
                >
                  {summary}
                </p>
              )}
            </div>

            {/*
              🔴 Пришпилені сигнали — розшук і вибракування. Вони в `<summary>`
              навмисно: сховати «авто в розшуку» під клік означає сховати рівно
              те, заради чого панель існує. Умова — `shouldPinCollapsedSignal`.
              У розгорнутому стані вони лишаються тут же, а не дублюються нижче.
            */}
            {pinned && report.wanted === "wanted" ? <WantedBlock report={report} /> : null}
            {pinned && report.scrapped ? <ScrappedBlock /> : null}
          </div>

          <ChevronDownIcon
            aria-hidden
            className="text-muted-foreground mt-0.5 size-4 shrink-0 transition-transform group-open:rotate-180"
          />
        </summary>

        <div className="mt-3 space-y-3">
          <p className="text-muted-foreground leading-relaxed">{status.body}</p>

          {/*
            Вердикт розшуку, який не пришпилено: `not_wanted` — добра новина, а
            `unknown` нічого не стверджує, і обидва за клік ховати безпечно.
            Помилка тут несиметрична: не побачити «в розшуку» коштує людині
            авто, не побачити «не в розшуку» не коштує нічого.

            ⚠️ `unknown` — один рядок замість врізки: коли решта даних реєстру
            поряд є, пів екрана під «ми не перевіряли» забирає місце в того, що
            ми таки перевірили. Твердження від цього не слабшає — воно те саме,
            і зрівняти його з `not_wanted` так само не можна.
          */}
          {report.wanted === "unknown" ? (
            <p className="text-muted-foreground flex items-start gap-2 leading-relaxed">
              <ShieldQuestionIcon aria-hidden className="mt-0.5 size-4 shrink-0" />
              {WANTED_UNKNOWN_LINE}
            </p>
          ) : pinned ? null : (
            <WantedBlock report={report} />
          )}

          {/* Вибракування без розшуку пришпилене вище; тут — лише якщо ні. */}
          {report.scrapped && !pinned ? <ScrappedBlock /> : null}

          {rows.length > 0 ? (
            <div>
              <h3 className="font-medium">Оголошення проти реєстру</h3>
              {mismatches === null ? null : (
                <p className="mt-1 leading-relaxed text-amber-600 dark:text-amber-400">
                  {mismatches}
                </p>
              )}
              {/*
                Два стовпці поруч — уся цінність фічі саме в тому, що
                розбіжність видно, не гортаючи. Підпис колонки повторюється в
                кожному рядку на вузькому екрані через `sm:` — на телефоні пара
                «реєстр / оголошення» лягає одна під одну.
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

          {actions.length > 0 ? (
            <div>
              <h3 className="font-medium">Реєстраційні дії з 2021 року</h3>
              {owners === null ? null : (
                <p className="text-muted-foreground mt-1 leading-relaxed">{owners}</p>
              )}
              <ol className="mt-2 space-y-1.5">
                {actions.map((action, index) => {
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
            продукту (#974). Чому це не стає мовчазним «усе гаразд» — у
            докстрінгу `shouldShowAuctionBlock` у `lib/listings/auction-report.ts`.
          */}
          <AuctionReport report={report.auction} />

          {/*
            Свіжість — тільки там, де реєстр справді щось показав, і всередині
            згортання: вона датує довідку, а не сигналізує про небезпеку.
          */}
          {freshness.length > 0 ? (
            <div className="text-muted-foreground pt-1 text-xs">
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
            </div>
          ) : null}
        </div>
      </details>

      {/*
        🔴 Атрибуція — **поза** `<details>`, і це ліцензія, а не оформлення.
        Підпис покриває два набори (МВС і реєстр розшуку Національної поліції), а
        вердикт розшуку в згорнутому стані на екрані лишається. Показані дані
        реєстру без атрибуції — порушення CC BY 4.0. Текст береться з відповіді
        дослівно: вигадувати своє формулювання не можна.
      */}
      {shouldShowAttribution(report) ? (
        <p className="text-muted-foreground border-t pt-3 text-xs">{report.attribution}</p>
      ) : null}
    </VehicleReportSection>
  );
}
