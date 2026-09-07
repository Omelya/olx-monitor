import type { Metadata } from "next";

import { MfaRequired } from "@/components/admin/mfa-required";
import { Metric, MetricGroup } from "@/components/admin/metric";
import { WindowSwitch } from "@/components/admin/window-switch";
import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { RefreshButton } from "@/components/refresh-button";
import { Badge } from "@/components/ui/badge";
import { parseWindowHours, toOverviewView } from "@/lib/admin/overview";
import { apiQuery } from "@/lib/api/server";

export const metadata: Metadata = { title: "Навантаження — Адмінка" };

// Знімок стану сервісу: кешувати його не можна за визначенням — екран
// дивляться, щоб побачити, що відбувається просто зараз.
export const dynamic = "force-dynamic";

/** Частка успішних як відсоток: `0.973` → `97,3%`. */
function percent(value: number): string {
  return `${(value * 100).toLocaleString("uk-UA", { maximumFractionDigits: 1 })}%`;
}

/** Мілісекунди в те, що читається оком: `1543` → `1,5 с`. */
function duration(ms: number): string {
  return ms >= 1000
    ? `${(ms / 1000).toLocaleString("uk-UA", { maximumFractionDigits: 1 })} с`
    : `${Math.round(ms)} мс`;
}

/** Мить у місцевому часі — без секунд, вони тут нічого не додають. */
function moment(iso: string): string {
  return new Date(iso).toLocaleString("uk-UA", { dateStyle: "short", timeStyle: "short" });
}

/** Підпис стану сторожа. Значення — рядки з бекенда, не літеральний юніон. */
const HEALTH_STATE: Record<string, { label: string; tone: "ok" | "bad" | "unknown" }> = {
  ok: { label: "Норма", tone: "ok" },
  degraded: { label: "Просідання", tone: "bad" },
  unknown: { label: "Невідомо", tone: "unknown" },
};

const HEALTH_VERDICT: Record<string, string> = {
  good: "добре",
  bad: "погане",
  neutral: "проміжне",
  too_small: "замала вибірка",
};

/**
 * Дашборд навантаження — головна сторінка адмінки.
 *
 * Чотири групи відповідають чотирьом різним питанням, і згруповані вони саме
 * тому: `polling` — що було за вікно, `health` — що про це думає сторож,
 * `olx` — що відбувається просто зараз, `queue` — скільки роботи попереду.
 * Плаский список із двадцяти чисел не давав би жодного з цих висновків.
 *
 * 🔴 **Кожне число підписане текстом із `description` відповідної схеми.**
 * Ті тексти написані рівно для цього екрана й пояснюють неочевидне: що
 * `total` рахує й походи, яких не було; що `skipped_backoff` — підмножина
 * `skipped`, а не сусідній статус; що вікно сторожа не дорівнює вікну знімка.
 *
 * 🔴 **Про ліміти до OLX сказано чесно.** Добової квоти в сервісі немає, тому
 * тут немає ні «залишку квоти», ні смужки «використано X із Y» — це були б
 * вигадані величини, за якими ухвалювали б рішення. Є рівно три справжні
 * числа, і вони названі своїми іменами: вільні слоти одночасності, відмови
 * 403 за вікно й фільтри, які сервіс сам пригальмував.
 *
 * ⚠️ **Часткова відповідь — норма, а не збій.** При недоступному Redis
 * бекенд віддає 200 із `null` у частині полів; такі клітинки показують
 * «невідомо» з причиною, а екран лишається на місці. Валитися цілком тут
 * найгірше з усього: його відкривають саме тоді, коли щось уже зламалося.
 */
export default async function AdminOverviewPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const windowHours = parseWindowHours((await searchParams).window_hours);
  const result = await apiQuery((client) =>
    client.GET("/admin/overview", { params: { query: { window_hours: windowHours } } }),
  );

  if (!result.ok) {
    // Єдина відмова, яку показуємо не як помилку: людина може виправити її
    // сама, і бекенд завів окремий код рівно заради цього екрана.
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося зібрати знімок" />;
  }

  const {
    windowHours: window,
    windowStart,
    windowEnd,
    polling,
    health,
    healthStale,
    olx,
    queue,
  } = toOverviewView(result.data);
  const healthState = health ? (HEALTH_STATE[health.state] ?? HEALTH_STATE.unknown) : null;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="font-heading text-xl font-medium">Навантаження на сервіс</h1>
          <p className="text-muted-foreground text-sm">
            Знімок на {moment(windowEnd)}. Вікно рахується з {moment(windowStart)}.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <WindowSwitch current={window} />
          <RefreshButton />
        </div>
      </div>

      <MetricGroup
        title={`Походи по фільтрах за ${window} год`}
        description="Що відбувалося за вікно: скільки разів сервіс ходив по фільтрах і чим це скінчилося. Єдина група, яка залежить від вибраного вікна."
      >
        <Metric
          label="Усього походів"
          value={polling.total}
          hint="Скільки рядків лишили походи за вікно — разом із тими, яких не було: лок, брак слота й бекоф теж лишають слід. Це знаменник частки успішних."
        />
        <Metric
          label="Частка успішних"
          value={polling.successRate}
          format={percent}
          hint="Частка успішних походів від усіх рядків вікна. Порожньо означає діру в даних, а не нульову успішність."
        />
        <Metric
          label="Успішних"
          value={polling.ok}
          hint="Походів, що дійшли до OLX і завершилися успішно."
        />
        <Metric
          label="Невдалих"
          value={polling.failed}
          hint="Походів, що впали з помилкою: мережа, розбір сторінки, 5xx від OLX."
        />
        <Metric
          label="Пропущено"
          value={polling.skipped}
          hint="Ширше, ніж здається: сюди потрапляє і «фільтр вимкнули або видалили між вибіркою й задачею», і «фільтр пригальмований після серії невдач»."
        />
        <Metric
          label="З них через бекоф"
          value={polling.skippedBackoff}
          hint="Скільки з пропущених припадає саме на бекоф після серії невдач. Це підмножина попереднього числа, а не окремий статус."
        />
        <Metric
          label="Не почалися: лок"
          value={polling.locked}
          hint="Походів, що не почалися, бо цей фільтр уже опитувався паралельно. Постійно велике число означає, що опитування не встигає за власним інтервалом."
        />
        <Metric
          label="Не почалися: немає слота"
          value={polling.busy}
          hint="Походів, що не почалися через брак вільного слота до OLX. Це видимий бік стелі одночасності."
        />
        <Metric
          label="Медіанна тривалість"
          value={polling.durationP50Ms}
          format={duration}
          hint="Медіанна тривалість походу. Рахується по всіх походах вікна, разом із невдалими: похід, що впав на третій сторінці, теж витратив час."
        />
        <Metric
          label="Тривалість p95"
          value={polling.durationP95Ms}
          format={duration}
          hint="Тривалість, у яку вклалися 95% походів. Розбіжність із медіаною в рази означає, що частина фільтрів дочитує сторінки, а не що сервіс загалом просів."
        />
        <Metric
          label="Запитів до OLX"
          value={polling.requests}
          hint="HTTP-запитів до OLX за вікно, разом із повтореними."
        />
        <Metric
          label="Повторів"
          value={polling.retries}
          hint="Скільки запитів довелося повторювати після 5xx, 429 або мережевого збою."
        />
      </MetricGroup>

      <MetricGroup
        title="Сторож частки успішних"
        description="Вердикт автоматичної перевірки: чи не просіло опитування настільки, щоб втручатися."
        action={
          healthState ? (
            <div className="flex shrink-0 items-center gap-2">
              {healthStale ? <Badge variant="outline">вердикт протух</Badge> : null}
              <Badge variant={healthState.tone === "bad" ? "destructive" : "secondary"}>
                {healthState.label}
              </Badge>
            </div>
          ) : null
        }
      >
        {health ? (
          <>
            <Metric
              label="Останнє вікно"
              value={health.total}
              hint={`Скільки походів було у вікні сторожа. Вікно сторожа — ${health.windowMinutes} хв, і воно власне: із вибраним вище не збігається й від нього не залежить.`}
            />
            <Metric
              label="Частка успішних у сторожа"
              value={health.successRate}
              format={percent}
              hint={`Частка успішних у вікні сторожа: ${health.ok} з ${health.total}. Вердикт останнього вікна — ${HEALTH_VERDICT[health.verdict] ?? health.verdict}.`}
            />
            <Metric
              label="Поганих вікон поспіль"
              value={health.consecutiveBad}
              hint="Скидається добрим вікном. Стан міняють лише серії однакових вікон, тож одне погане ще не робить стан «просіданням»."
            />
            <Metric
              label="Добрих вікон поспіль"
              value={health.consecutiveGood}
              hint="Скидається поганим вікном."
            />
            <div className="text-muted-foreground text-xs leading-relaxed sm:col-span-2 lg:col-span-4">
              Перевірено {moment(health.checkedAt)}; стан «{healthState?.label.toLowerCase()}»
              тримається з {moment(health.changedAt)}.
            </div>
          </>
        ) : (
          <p className="text-muted-foreground text-sm sm:col-span-2 lg:col-span-4">
            Вердикту ще (чи вже) немає: свіжий стенд, де перевірка не встигла відпрацювати, або
            недоступний Redis. Це не помилка й не «все погано» — просто висновку немає.
          </p>
        )}
      </MetricGroup>

      <MetricGroup
        title="Одночасність запитів до OLX"
        description="Скільки запитів до OLX іде просто зараз. Група описує поточну мить і від вибраного вікна не залежить."
      >
        <Metric
          label="Стеля одночасних"
          value={olx.slotsTotal}
          hint="Скільки запитів до OLX сервіс дозволяє собі робити одночасно — на всі процеси воркера разом. Береться з конфіга, тож відоме навіть при недоступному Redis."
        />
        <Metric
          label="Слотів зайнято"
          value={olx.slotsBusy}
          hint="Скільки слотів зайнято просто зараз."
        />
        <Metric
          label="Слотів вільно"
          value={olx.slotsFree}
          hint="Скільки запитів можна почати цю мить. Це і є «залишок ліміту до OLX» у тому єдиному сенсі, у якому він існує."
        />
        <Metric
          label="Активних перевірок"
          value={olx.activePolls}
          hint="Скільки фільтрів опитується просто зараз. Може перевищувати кількість зайнятих слотів: похід тримає лок увесь час, а слот — лише поки триває сам HTTP-запит."
        />
        <Metric
          label="Відмов 403 за вікно"
          value={polling.blocked}
          hint="Скільки разів OLX відмовив нам 403-ю (WAF). Головне число «наскільки ми вже надокучили»: зростання тут — привід зменшити одночасність, а не шукати помилку в коді."
        />
        <Metric
          label="Фільтрів на бекофі"
          value={olx.filtersBackedOff}
          hint="Скільки фільтрів сервіс сам пригальмував після серії невдач. Разом із відмовами 403 це вся реакція OLX на наше навантаження, яку сервіс бачить."
        />
        <div className="sm:col-span-2 lg:col-span-4">
          <InfoNote>
            Добової квоти до OLX у сервісі <strong>немає</strong> — ані лічильника «стільки запитів
            на добу дозволено», ані домовленості з таким числом не існує. Усе, що обмежує наші
            походи, — це стеля одночасних запитів і власна реакція на відмови, тобто три числа вище:
            вільні слоти, відмови 403 і фільтри на бекофі.
          </InfoNote>
        </div>
      </MetricGroup>

      <MetricGroup
        title="Черга роботи"
        description="Скільки роботи чекає просто зараз. Група описує поточну мить і від вибраного вікна не залежить."
      >
        <Metric
          label="Фільтрів дозріло"
          value={queue.filtersDue}
          hint="Скільки фільтрів дозріло до опитування просто зараз: увімкнених, у живого користувача, у яких минув власний інтервал. Без стелі пачки, тож видно справжній розмір черги."
        />
        <Metric
          label="Фільтрів увімкнено"
          value={queue.filtersActive}
          hint="Скільки увімкнених фільтрів живих користувачів усього. Знаменник до попереднього числа: 17 з 20 означає затор, 17 з 4000 — звичайний ритм."
        />
        <Metric
          label="Стежень дозріло"
          value={queue.watchesDue}
          hint="Скільки стежень за окремими оголошеннями дозріло. Верхня оцінка: для знятих оголошень воркер застосовує ще й зростаючу відстрочку, яку цей підрахунок не відтворює."
        />
      </MetricGroup>
    </div>
  );
}
