import type { Metadata } from "next";

import { ApiErrorState } from "@/components/api-error-state";
import { InfoNote } from "@/components/info-note";
import { PlanGrid } from "@/components/plans/plan-grid";
import { readMe } from "@/lib/auth/me";
import { readSession } from "@/lib/auth/session";
import { isTokenUsable } from "@/lib/auth/tokens";
import { pageTitle } from "@/lib/brand";
import { PLAN_CHANGE_NOTE } from "@/lib/plans/contract";
import { readPlans } from "@/lib/plans/data";

export const metadata: Metadata = { title: pageTitle("Полиці") };

// Позначка «ваша полиця» залежить від того, хто відкрив сторінку, а полицю
// міняє адміністратор поза цією сторінкою — кешувати не можна.
export const dynamic = "force-dynamic";

/**
 * Сітка полиць — «а що буває взагалі».
 *
 * Пара до блоку в налаштуваннях, і питання в них різні: там «що в мене
 * зараз» (числа з `GET /me`), тут «чим полиці різняться» (сітка з
 * `GET /plans`). Тому дві сторінки, а не одна: людині, яка хоче зрозуміти
 * різницю, не треба показувати власні межі втретє, а тій, що прийшла в
 * налаштування, — усю сітку.
 *
 * Маршрут **публічний** (`PLANS_ROUTE` у `PUBLIC_ROUTES`), як і сам ендпоінт:
 * прайс дивляться до реєстрації. Позначка «ваша полиця» для гостя просто не
 * малюється — це звичайний випадок, а не помилка.
 */
export default async function PlansPage() {
  const plans = await readPlans();
  const current = await readCurrentPlan();

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Полиці</h1>
        <p className="text-muted-foreground text-sm">
          Чим відрізняються тарифи сервісу — усі межі поруч.
        </p>
      </div>

      {plans.ok ? (
        <PlanGrid plans={plans.plans} current={current} />
      ) : (
        <ApiErrorState failure={plans.failure} title="Не вдалося завантажити полиці" />
      )}

      <InfoNote>{PLAN_CHANGE_NOTE}</InfoNote>
    </div>
  );
}

/**
 * Полиця того, хто відкрив сторінку, — або `undefined`.
 *
 * Придатність токена перевіряємо **до** `readMe()` навмисно, і тією самою
 * функцією, що й `apiQuery` (`isTokenUsable`): без сесії — або з протухлою —
 * він робить `redirect("/login")`, і публічна сторінка тарифів перетворилася б
 * на сторінку входу для гостя, тобто саме для того, заради кого її й зробили
 * публічною. Оновити токен тут неможливо: під час рендеру RSC куки не пишуться
 * (це робить middleware), а він на цей маршрут не заходить — маршрут у
 * `PUBLIC_ROUTES`.
 *
 * Непрочитаний профіль теж дає `undefined`, і сітка малюється без позначки:
 * та сама доктрина, що в `auth/me.ts`. Написати «ви тут» під чужою полицею
 * гірше, ніж не написати ніде.
 */
async function readCurrentPlan(): Promise<string | undefined> {
  if (!isTokenUsable((await readSession()).accessToken)) {
    return undefined;
  }
  return (await readMe())?.plan;
}
