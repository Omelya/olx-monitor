import { ArrowLeftIcon } from "lucide-react";
import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { AuditList } from "@/components/admin/audit-list";
import { Metric, MetricGroup } from "@/components/admin/metric";
import { MfaRequired } from "@/components/admin/mfa-required";
import { AccessBadges, PlanBadge, RoleBadge } from "@/components/admin/user-badges";
import { UserActions } from "@/components/admin/user-actions";
import { UserContentViewer } from "@/components/admin/user-content";
import { ApiErrorState } from "@/components/api-error-state";
import { ButtonLink } from "@/components/button-link";
import { InfoNote } from "@/components/info-note";
import { Card, CardContent } from "@/components/ui/card";
import { listUserAudit, readUserCard } from "@/lib/admin/data";
import { availableActions } from "@/lib/admin/users-contract";
import { readMe } from "@/lib/auth/me";
import { isSuperadmin } from "@/lib/auth/roles";
import { ADMIN_USERS_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: "Картка користувача — Адмінка" };

export const dynamic = "force-dynamic";

/** Скільки записів історії показати в картці. Уся стрічка живе в `/admin/audit`. */
const CARD_AUDIT_LIMIT = 20;

function moment(iso: string): string {
  return new Date(iso).toLocaleString("uk-UA", { dateStyle: "short", timeStyle: "short" });
}

/**
 * Картка одного акаунта: числа, стан, дії й історія того, що з ним робили.
 *
 * 🔴 **Дії відповідають ролі того, хто дивиться.** Роль читається тут через
 * `readMe()` — тобто свіжою з бекенда, а не з куки, — і від неї залежить, чи
 * побачить людина полицю й видачу ролі взагалі. Модератор їх не бачить ніяк:
 * заблокована кнопка була б обіцянкою, яку інтерфейс не може виконати (див.
 * `components/admin/user-actions.tsx`).
 *
 * 🔴 **Гейтом ця перевірка не є.** Права боронить бекенд: `403
 * superadmin_required` прийде незалежно від того, що намалював цей файл. Тут
 * вирішується лише видимість — рівно як у `(admin)/layout.tsx`.
 *
 * ⚠️ **Історія в картці — це дії НАД акаунтом, а не ЙОГО дії.** Якщо ця людина
 * сама адміністратор, зроблене нею лежить у загальній стрічці `/admin/audit`.
 * Дві різні відповіді на два різні питання, і підпис на екрані це каже прямо.
 */
export default async function AdminUserCardPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  // Нечислове в адресі — це не «користувача не знайдено», а неіснуючий
  // маршрут: у API з таким шляхом іти нема з чим.
  if (!/^\d+$/.test(id)) {
    notFound();
  }
  const userId = Number(id);

  // Профіль того, хто дивиться, потрібен незалежно від того, чи прочиталася
  // картка, — тож обидва запити йдуть паралельно.
  const [result, me] = await Promise.all([readUserCard(userId), readMe()]);

  if (!result.ok) {
    if (result.failure.code === "admin_mfa_required") {
      return <MfaRequired message={result.failure.message} />;
    }
    if (result.failure.status === 404) {
      notFound();
    }
    return <ApiErrorState failure={result.failure} title="Не вдалося завантажити картку" />;
  }

  const user = result.data;
  const audit = await listUserAudit(userId, CARD_AUDIT_LIMIT);
  const canManageRoles = isSuperadmin(me?.role);
  // Та сама чиста функція, що всередині `UserActions`: розкладка «хто що
  // бачить» лишається в одному місці, і сторінка не заводить власного правила
  // про те, кому показувати вміст.
  const actions = availableActions(canManageRoles);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-3">
        <ButtonLink
          href={ADMIN_USERS_ROUTE}
          variant="ghost"
          size="sm"
          className="text-muted-foreground -ml-3 w-fit"
        >
          <ArrowLeftIcon aria-hidden data-icon="inline-start" />
          До переліку
        </ButtonLink>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <h1 className="font-heading text-xl font-medium break-all">{user.email}</h1>
          <RoleBadge role={user.role} />
          <PlanBadge plan={user.plan} />
          <AccessBadges isActive={user.is_active} isDeleted={user.is_deleted} />
        </div>
        <p className="text-muted-foreground text-sm">
          Акаунт #{user.id}, зареєстрований {moment(user.created_at)}.
        </p>
      </div>

      <Card>
        <CardContent className="flex flex-col gap-4 pt-6">
          <div className="flex flex-col gap-1">
            <h2 className="font-heading text-base font-medium">Дії над акаунтом</h2>
            <p className="text-muted-foreground text-xs leading-relaxed">
              {canManageRoles
                ? "Кожна дія лишає незмінний запис у журналі: хто, коли, над ким і навіщо."
                : "Кожна дія лишає незмінний запис у журналі. Полиці й ролі роздає суперадмін — цих дій тут немає."}
            </p>
          </div>
          <UserActions
            userId={user.id}
            email={user.email}
            isActive={user.is_active}
            currentPlan={user.plan}
            currentRole={user.role}
            canManageRoles={canManageRoles}
          />
        </CardContent>
      </Card>

      {/*
        🔴 Перегляд вмісту — **окрема картка, а не кнопка серед решти дій**, і
        цей поділ повторює той, що на бекенді. Решта дій щось міняє в акаунті;
        ця нічого не міняє й натомість показує чужі особисті дані. Спільний
        рядок кнопок ставив би її в один ряд із «змінити полицю» — тобто
        вчив би, що це така сама рутина.

        Модератор цієї картки не бачить узагалі (не бачить заблокованою):
        `availableActions().viewContent` false, і сам маршрут віддасть йому той
        самий 403, що й сторонньому.
      */}
      {actions.viewContent ? (
        <Card>
          <CardContent className="flex flex-col gap-4 pt-6">
            <div className="flex flex-col gap-1">
              <h2 className="font-heading text-base font-medium">Вміст акаунта</h2>
              <p className="text-muted-foreground text-xs leading-relaxed">
                Фільтри людини й оголошення, які вони знайшли. Дефолт адмінки — числа; вміст
                показується окремою дією, з обов&apos;язковою причиною, і кожен такий перегляд лишає
                рядок у журналі.
              </p>
            </div>
            <UserContentViewer userId={user.id} email={user.email} />
          </CardContent>
        </Card>
      ) : null}

      <MetricGroup
        title="Стан акаунта"
        description="Чим людина може користуватися й що заважає їй отримувати сповіщення."
      >
        <Metric
          label="Пошта підтверджена"
          value={user.email_verified ? 1 : 0}
          format={() => (user.email_verified ? "так" : "ні")}
          hint={
            user.email_verified_at
              ? `Підтверджено ${moment(user.email_verified_at)}.`
              : "Непідтверджена пошта закриває частину дій у сервісі — це найчастіша причина скарг «нічого не працює»."
          }
        />
        <Metric
          label="Двофакторна автентифікація"
          value={user.mfa_enabled ? 1 : 0}
          format={() => (user.mfa_enabled ? "увімкнена" : "вимкнена")}
          hint="Тільки прапорець: ні секрета, ні кодів відновлення адміністраторові не показують — вони не виїжджають з бази взагалі."
        />
        <Metric
          label="Каналів сповіщень"
          value={user.active_channels}
          hint="Скільки в людини увімкнених каналів. Без конфігурації: у ній лежать адреси й секрети вебхуків. Нуль — вичерпна відповідь на «чому вона не отримує сповіщень»."
        />
        <Metric
          label="Доступ"
          value={user.is_active ? 1 : 0}
          format={() => (user.is_active ? "є" : "заблоковано")}
          hint={
            user.is_deleted
              ? "Людина ще й видалила акаунт сама — це її рішення й воно зворотне входом протягом двох тижнів. Блокування (наше й безстрокове) — інший стан, вони співіснують."
              : "Заблокований акаунт не входить у сервіс, і його фільтри не опитуються. Нічого при цьому не видаляється."
          }
        />
      </MetricGroup>

      <MetricGroup
        title="Навантаження акаунта"
        description="Чим цей акаунт коштує нам і OLX. Усі числа — про поточний стан, а не про історію."
      >
        <Metric
          label="Увімкнених фільтрів"
          value={user.aggregates.active_filters}
          hint="Скільки фільтрів людини зараз увімкнено. Вимкнені й видалені не рахуються — вони нічого не коштують."
        />
        <Metric
          label="Живих стежень"
          value={user.aggregates.active_watches}
          hint="Стеження за окремими оголошеннями. Стеження у стані «видалено» сюди не входять: воркер за ними більше не ходить ніколи."
        />
        <Metric
          label="Оголошень у роботі"
          value={user.aggregates.listings_in_progress}
          hint="Скільки різних ЖИВИХ оголошень зараз знаходять УВІМКНЕНІ фільтри цієї людини. Це не «все, що фільтри колись знайшли»: зняті й заархівовані сюди не входять, інакше число росло б назавжди."
        />
        <Metric
          label="Сповіщень за добу"
          value={user.aggregates.notifications_last_day}
          hint="Скільки сповіщень створено для цієї людини за останню добу."
        />
        <Metric
          label="Проходів опитування за добу"
          value={user.aggregates.load.poll_runs}
          hint="Скільки разів сервіс сходив по фільтрах цієї людини за добу."
        />
        <Metric
          label="Запитів до OLX за добу"
          value={user.aggregates.load.olx_requests}
          hint="Головне число картки: саме воно, а не кількість фільтрів, показує, хто з'їдає спільну квоту до чужого API. Фільтр із широким запитом гортає десятки сторінок за прохід, вузький — одну."
        />
        <div className="sm:col-span-2 lg:col-span-4">
          <InfoNote>
            Навантаження рахується <strong>лише за фільтрами, які ще існують</strong>. Видалений
            учора фільтр забрав свої походи з цих чисел разом із собою — тобто це оцінка «скільки
            акаунт коштує нам зараз», а не повний історичний підсумок по ньому.
          </InfoNote>
        </div>
      </MetricGroup>

      <div className="flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h2 className="font-heading text-base font-medium">Що робили з цим акаунтом</h2>
          <p className="text-muted-foreground text-xs leading-relaxed">
            Останні {CARD_AUDIT_LIMIT} записів журналу про цей акаунт. Це дії <strong>над</strong>{" "}
            ним; якщо ця людина сама адміністратор, зроблене <strong>нею</strong> лежить у загальній
            стрічці журналу.
          </p>
        </div>
        {!audit.ok ? (
          <ApiErrorState failure={audit.failure} title="Не вдалося завантажити історію акаунта" />
        ) : audit.data.items.length === 0 ? (
          <p className="text-muted-foreground rounded-xl border border-dashed px-4 py-8 text-center text-sm">
            З цим акаунтом ще нічого не робили.
          </p>
        ) : (
          <AuditList items={audit.data.items} showTarget={false} />
        )}
      </div>
    </div>
  );
}
