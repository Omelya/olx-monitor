"use client";

import { LockIcon, LockOpenIcon, ShieldIcon, TagIcon } from "lucide-react";
import { useState } from "react";

import { ReasonDialog } from "@/components/admin/reason-dialog";
import { Button } from "@/components/ui/button";
import { PLAN_LABEL, ROLE_LABEL } from "@/lib/admin/labels";
import {
  blockUserAction,
  setUserPlanAction,
  setUserRoleAction,
  unblockUserAction,
} from "@/lib/admin/users-actions";
import { availableActions } from "@/lib/admin/users-contract";
import type { PlanName, UserRole } from "@/lib/api/types";

/**
 * Дії над акаунтом — рівно ті, які дозволені **тому, хто дивиться**.
 *
 * 🔴 **Модератору полиця й роль не показуються взагалі — не заблокованою
 * кнопкою, а ніяк.** Заблокована кнопка — це обіцянка, яку інтерфейс не може
 * виконати: вона каже «ця дія тут існує, просто не для тебе», і людина
 * витрачає час на з'ясування, що треба натиснути, щоб її розблокувати.
 * Правило видимості одне: у розділі є те, що можна зробити.
 *
 * 🔴 **Це не гейт доступу.** Права боронить бекенд — `403 superadmin_required`
 * прийде незалежно від того, що намалював цей компонент (див. `roles.ts`).
 * Тут вирішується лише те, що **показувати**.
 *
 * ⚠️ **Себе в цьому списку не буває.** Заблокувати себе бекенд не дасть
 * (`self_block`), і роль собі змінити теж (`self_role_change`). Кнопки все
 * одно показуються: приховати їх означало б, що адміністратор, який відкрив
 * власну картку, побачить розділ без дій і вирішить, що прав у нього немає.
 * Відмова з поясненням чесніша за порожнечу.
 */
export function UserActions({
  userId,
  email,
  isActive,
  currentPlan,
  currentRole,
  canManageRoles,
}: {
  userId: number;
  email: string;
  isActive: boolean;
  currentPlan: PlanName;
  currentRole: UserRole;
  /** Чи є в того, хто дивиться, права суперадміна. Від цього залежить видимість. */
  canManageRoles: boolean;
}) {
  // Розкладка «хто що бачить» живе окремою чистою функцією, щоб її перевіряв
  // `node --test`: помилка в ній коштує дорого в обидва боки, а умова в JSX
  // не перевіряється нічим.
  const actions = availableActions(canManageRoles);

  return (
    <div className="flex flex-wrap gap-2">
      {isActive ? (
        <ReasonDialog
          destructive
          reasonRequired
          trigger={
            <Button variant="destructive" size="sm">
              <LockIcon aria-hidden data-icon="inline-start" />
              Заблокувати
            </Button>
          }
          title="Заблокувати акаунт?"
          description={
            <>
              {email} не зможе увійти, а його фільтри перестануть опитуватися. Нічого не
              видаляється: фільтри, стеження, канали й історія лишаються на місці й повернуться в
              роботу від розблокування.
            </>
          }
          reasonHint="Для блокування вона обов'язкова."
          confirmLabel="Заблокувати"
          pendingLabel="Блокуємо…"
          successMessage="Акаунт заблоковано"
          onConfirm={(reason) => blockUserAction(userId, reason)}
        />
      ) : (
        <ReasonDialog
          reasonRequired={false}
          trigger={
            <Button variant="outline" size="sm">
              <LockOpenIcon aria-hidden data-icon="inline-start" />
              Розблокувати
            </Button>
          }
          title="Розблокувати акаунт?"
          description={
            <>
              {email} знову зможе увійти, а його фільтри повернуться в опитування. Стан просто
              повернеться до того, яким був до блокування — нічого додатково не вмикається.
            </>
          }
          confirmLabel="Розблокувати"
          pendingLabel="Розблоковуємо…"
          successMessage="Акаунт розблоковано"
          onConfirm={(reason) => unblockUserAction(userId, reason)}
        />
      )}

      {/* 🔴 Ці дві дії існують лише для суперадміна — і для модератора їх тут
          немає, а не «є, але сірі». */}
      {actions.plan ? <PlanDialog userId={userId} email={email} currentPlan={currentPlan} /> : null}
      {actions.role ? <RoleDialog userId={userId} email={email} currentRole={currentRole} /> : null}
    </div>
  );
}

/** Радіо-перемикач у діалозі: варіантів два-три, випадний список тут зайвий. */
function ChoiceField<T extends string>({
  legend,
  name,
  options,
  value,
  onChange,
}: {
  legend: string;
  name: string;
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="mb-1.5 text-sm font-medium">{legend}</legend>
      <div className="flex flex-wrap gap-3">
        {options.map((option) => (
          <label key={option.value} className="flex items-center gap-2 text-sm">
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={value === option.value}
              onChange={() => onChange(option.value)}
              className="accent-primary size-4"
            />
            {option.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

const PLAN_OPTIONS: readonly { value: PlanName; label: string }[] = [
  { value: "free", label: PLAN_LABEL.free },
  { value: "paid", label: PLAN_LABEL.paid },
];

/**
 * Зміна полиці. Причина **необов'язкова** — це звичайна робота підтримки, і
 * вимагати пояснення там, де його нема з чого писати, означає отримати «.» у
 * кожному рядку журналу.
 */
function PlanDialog({
  userId,
  email,
  currentPlan,
}: {
  userId: number;
  email: string;
  currentPlan: PlanName;
}) {
  const [plan, setPlan] = useState<PlanName>(currentPlan);

  return (
    <ReasonDialog
      reasonRequired={false}
      trigger={
        <Button variant="outline" size="sm">
          <TagIcon aria-hidden data-icon="inline-start" />
          Змінити полицю
        </Button>
      }
      title="Виставити полицю"
      description={
        <>
          Зараз у {email} — «{PLAN_LABEL[currentPlan]}». Ліміти нової полиці почнуть діяти одразу.
        </>
      }
      reasonHint="Вужча полиця нічого не вимикає заднім числом: наявні фільтри лишаються робочими, просто наступний створити вже не вийде."
      extraFields={
        <ChoiceField
          legend="Полиця"
          name="plan"
          options={PLAN_OPTIONS}
          value={plan}
          onChange={setPlan}
        />
      }
      confirmLabel="Виставити"
      pendingLabel="Зберігаємо…"
      successMessage="Полицю змінено"
      onConfirm={(reason) => setUserPlanAction(userId, plan, reason)}
    />
  );
}

const ROLE_OPTIONS: readonly { value: UserRole; label: string }[] = [
  { value: "user", label: ROLE_LABEL.user },
  { value: "moderator", label: ROLE_LABEL.moderator },
  { value: "superadmin", label: ROLE_LABEL.superadmin },
];

/**
 * Видача ролі. Причина **обов'язкова**: видачу прав читають у зворотному
 * порядку — «хто зробив цю людину модератором і навіщо».
 */
function RoleDialog({
  userId,
  email,
  currentRole,
}: {
  userId: number;
  email: string;
  currentRole: UserRole;
}) {
  const [role, setRole] = useState<UserRole>(currentRole);

  return (
    <ReasonDialog
      reasonRequired
      trigger={
        <Button variant="outline" size="sm">
          <ShieldIcon aria-hidden data-icon="inline-start" />
          Змінити роль
        </Button>
      }
      title="Змінити роль"
      description={
        <>
          Зараз у {email} — «{ROLE_LABEL[currentRole]}». Роль міняє те, що людина бачить і може
          робити в адмінці, і починає діяти з наступного запиту.
        </>
      }
      reasonHint="Для видачі ролі вона обов'язкова."
      extraFields={
        <ChoiceField
          legend="Роль"
          name="role"
          options={ROLE_OPTIONS}
          value={role}
          onChange={setRole}
        />
      }
      confirmLabel="Змінити роль"
      pendingLabel="Зберігаємо…"
      successMessage="Роль змінено"
      onConfirm={(reason) => setUserRoleAction(userId, role, reason)}
    />
  );
}
