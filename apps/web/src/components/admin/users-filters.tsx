import { SearchIcon, XIcon } from "lucide-react";

import { ButtonLink } from "@/components/button-link";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PLAN_LABEL, ROLE_LABEL } from "@/lib/admin/labels";
import { usersFilterHref, type ActivityFilter, type UsersQuery } from "@/lib/admin/users-params";
import type { PlanName, UserRole } from "@/lib/api/types";
import { ADMIN_USERS_ROUTE } from "@/lib/routes";
import { cn } from "@/lib/utils";

/**
 * Пошук і фільтри списку користувачів.
 *
 * **Форма з `method="get"` і чипси-посилання, без жодного `"use client"`.**
 * Пошук за поштою — це `<form>`, яка сама складає `?email=`: браузер уміє це з
 * 1995 року, а клієнтський стан тут не дав би нічого, крім втраченої адреси.
 * Решта фільтрів — звичайні посилання, тож зріз пересилається одним URL і
 * переживає «назад».
 *
 * ⚠️ **Приховані поля у формі обов'язкові.** `method="get"` викидає з адреси
 * все, чого немає у формі, — тобто пошук скинув би вибрану роль і полицю, і
 * список мовчки поїхав би ширше, ніж людина просила.
 */

const ROLE_OPTIONS: readonly (UserRole | null)[] = [null, "user", "moderator", "superadmin"];
const PLAN_OPTIONS: readonly (PlanName | null)[] = [null, "free", "paid"];
const ACTIVITY_OPTIONS: readonly (ActivityFilter | null)[] = [null, "active", "blocked"];

const ACTIVITY_LABEL: Record<ActivityFilter, string> = {
  active: "Живі",
  blocked: "Заблоковані",
};

function Chip({ href, active, children }: { href: string; active: boolean; children: string }) {
  return (
    <ButtonLink
      href={href}
      size="sm"
      variant={active ? "default" : "outline"}
      aria-current={active ? "true" : undefined}
      className={cn("h-8 rounded-full px-3 text-xs", active ? undefined : "text-muted-foreground")}
    >
      {children}
    </ButtonLink>
  );
}

function ChipRow({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="text-muted-foreground w-16 shrink-0 text-xs">{label}</span>
      {children}
    </div>
  );
}

export function UsersFilters({ query }: { query: UsersQuery }) {
  return (
    <div className="flex flex-col gap-3">
      <form method="get" action={ADMIN_USERS_ROUTE} className="flex flex-wrap items-center gap-2">
        {/* Без цих трьох рядків пошук скинув би решту фільтрів: `method="get"`
            бере в адресу рівно те, що є у формі, і нічого більше. */}
        {query.role === null ? null : <input type="hidden" name="role" value={query.role} />}
        {query.plan === null ? null : <input type="hidden" name="plan" value={query.plan} />}
        {query.activity === null ? null : (
          <input type="hidden" name="activity" value={query.activity} />
        )}
        <Input
          type="search"
          name="email"
          defaultValue={query.email}
          placeholder="Пошук за поштою"
          aria-label="Пошук за поштою"
          className="h-9 w-full sm:w-72"
        />
        <Button type="submit" size="sm" variant="outline">
          <SearchIcon aria-hidden data-icon="inline-start" />
          Знайти
        </Button>
        {query.email === "" ? null : (
          <ButtonLink
            href={usersFilterHref(query, { email: "" })}
            size="sm"
            variant="ghost"
            className="text-muted-foreground"
          >
            <XIcon aria-hidden data-icon="inline-start" />
            Скинути пошук
          </ButtonLink>
        )}
      </form>

      <ChipRow label="Роль">
        {ROLE_OPTIONS.map((role) => (
          <Chip
            key={role ?? "any"}
            href={usersFilterHref(query, { role })}
            active={query.role === role}
          >
            {role === null ? "Будь-яка" : ROLE_LABEL[role]}
          </Chip>
        ))}
      </ChipRow>

      <ChipRow label="Полиця">
        {PLAN_OPTIONS.map((plan) => (
          <Chip
            key={plan ?? "any"}
            href={usersFilterHref(query, { plan })}
            active={query.plan === plan}
          >
            {plan === null ? "Будь-яка" : PLAN_LABEL[plan]}
          </Chip>
        ))}
      </ChipRow>

      <ChipRow label="Доступ">
        {ACTIVITY_OPTIONS.map((activity) => (
          <Chip
            key={activity ?? "any"}
            href={usersFilterHref(query, { activity })}
            active={query.activity === activity}
          >
            {activity === null ? "Будь-який" : ACTIVITY_LABEL[activity]}
          </Chip>
        ))}
      </ChipRow>
    </div>
  );
}
