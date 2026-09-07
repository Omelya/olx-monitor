import { Badge } from "@/components/ui/badge";
import type { PlanName, UserRole } from "@/lib/api/types";
import { PLAN_LABEL, ROLE_LABEL } from "@/lib/admin/labels";

/**
 * Позначки стану акаунта — роль, полиця, блокування, видалення.
 *
 * 🔴 **Заблоковано й видалено — це різні стани, і вони співіснують.**
 * `is_active = false` — наше рішення, безстрокове; `is_deleted` — рішення
 * самої людини (`DELETE /me`), зворотне входом протягом двох тижнів. Одна
 * позначка на двох означала б, що адміністратор розблоковує акаунт, який
 * ніхто не блокував, і дивується, чому людина досі не заходить.
 */

/** Роль. Звичайного користувача не позначаємо: це стан за замовчуванням. */
export function RoleBadge({ role }: { role: UserRole }) {
  if (role === "user") {
    return null;
  }
  return (
    <Badge variant={role === "superadmin" ? "default" : "secondary"}>{ROLE_LABEL[role]}</Badge>
  );
}

/** Полиця. Показуємо обидві: «безкоштовна» — це теж відповідь, а не порожнеча. */
export function PlanBadge({ plan }: { plan: PlanName }) {
  return <Badge variant={plan === "paid" ? "secondary" : "outline"}>{PLAN_LABEL[plan]}</Badge>;
}

/**
 * Стан доступу. Живий акаунт позначки не отримує — інакше в списку з двадцяти
 * рядків двадцять однакових значків, серед яких заблокований не помітний.
 */
export function AccessBadges({ isActive, isDeleted }: { isActive: boolean; isDeleted: boolean }) {
  return (
    <>
      {isActive ? null : <Badge variant="destructive">Заблоковано</Badge>}
      {isDeleted ? (
        <Badge variant="outline" title="Людина видалила акаунт сама — це не блокування">
          Видалено власником
        </Badge>
      ) : null}
    </>
  );
}
