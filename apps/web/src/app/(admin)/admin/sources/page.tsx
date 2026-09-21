import type { Metadata } from "next";

import { MfaRequired } from "@/components/admin/mfa-required";
import { SourceSwitch } from "@/components/admin/source-switch";
import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { readSources } from "@/lib/admin/data";
import { readMe } from "@/lib/auth/me";
import { isSuperadmin } from "@/lib/auth/roles";

export const metadata: Metadata = { title: "Джерела — Адмінка" };

export const dynamic = "force-dynamic";

/**
 * Джерела збору оголошень — єдиний розділ адмінки, що міняє не чийсь акаунт, а
 * поведінку самого сервісу.
 *
 * 🔴 **Окремий розділ, а не тумблер на дашборді.** Дашборд відповідає на
 * питання «що зараз із сервісом» і не містить жодної кнопки, яка щось змінює;
 * перемикач, підмішаний у ряд метрик, читався б як ще одне число й натискався
 * б ненавмисно. Розділ на два рядки дешевший за таку помилку.
 *
 * 🔴 **Підписи — про поведінку сервісу, а не про змінні оточення.** На екрані
 * немає ні `AUTORIA_ENABLED`, ні слова «прапорець»: адміністратор ухвалює
 * рішення «збирати чи не збирати з AUTO.RIA», і назва змінної в конфігу йому
 * для цього не потрібна. Технічний ключ показується дрібним шрифтом поруч —
 * рівно щоб було що назвати в розмові з розробником.
 *
 * ⚠️ **Найважливіший рядок екрана — про те, чого вимкнення НЕ робить.**
 * Найімовірніше хибне очікування від тумблера «вимкнути джерело» — що він
 * прибере зібране. Сказати це треба до натискання, а не в тості після.
 */
export default async function AdminSourcesPage() {
  const [result, me] = await Promise.all([readSources(), readMe()]);

  if (!result.ok) {
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося прочитати стан джерел" />;
  }

  // Модератор цей розділ бачить, але не перемикає — той самий поділ, що в
  // решті адмінки. Правда про права лишається на сервері: тут ми лише не
  // показуємо кнопку, яку бекенд однаково не пропустить.
  const canSwitch = isSuperadmin(me?.role);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <h1 className="font-heading text-xl font-medium">Джерела оголошень</h1>
        <p className="text-muted-foreground max-w-3xl text-sm leading-relaxed">
          Звідки сервіс збирає оголошення. Зміна діє <strong>одразу</strong>, без перезапуску: збір
          підхоплює її протягом хвилини.
        </p>
      </div>

      <InfoNote>
        <strong>Вимкнення не видаляє вже зібрані оголошення.</strong> Воно лише припиняє нові походи
        в джерело — усе, що вже в базі, лишається на місці й далі показується у фільтрах і
        сповіщеннях. Увімкнути назад можна тут-таки, і збір продовжиться з наступного проходу.
      </InfoNote>

      <ul className="flex flex-col gap-3">
        {result.data.sources.map((source) => (
          <li
            key={source.key}
            className="bg-card flex flex-wrap items-center justify-between gap-4 rounded-xl border p-4"
          >
            <div className="flex min-w-0 flex-col gap-1">
              <p className="font-medium">Збирати оголошення з {source.label}</p>
              <p className="text-muted-foreground text-sm leading-relaxed">
                {source.enabled
                  ? `Сервіс зараз ходить у ${source.label} і додає знайдене до результатів фільтрів.`
                  : `Сервіс зараз не ходить у ${source.label}. Нові оголошення звідти не з'являються.`}
              </p>
              <p className="text-muted-foreground text-xs">
                {/*
                  `origin` — не технічна подробиця, а відповідь на питання «це
                  хтось так вирішив чи так налаштований сервер». Без неї
                  «увімкнено» не відрізнити від «хтось увімкнув».
                */}
                {source.origin === "database"
                  ? "Значення виставлене тут, в адмінці — воно перекриває налаштування сервера."
                  : "Значення взяте з налаштувань сервера — тут його ще не змінювали."}{" "}
                <span className="font-mono">{source.key}</span>
              </p>
            </div>
            <SourceSwitch
              source={source}
              disabled={!canSwitch}
              disabledHint="Перемикати джерела може лише суперадміністратор"
            />
          </li>
        ))}
      </ul>
    </div>
  );
}
