import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { ACTION_IS_SENSITIVE, ACTION_LABEL, detailEntries } from "@/lib/admin/labels";
import type { AdminAuditRead } from "@/lib/api/types";
import { adminUserRoute } from "@/lib/routes";

/**
 * Стрічка адміністративних дій — спільна для журналу й для картки акаунта.
 *
 * 🔴 **`details` виводиться підписаними парами, а не сирим JSON.** Журнал
 * читають, щоб зрозуміти, що сталося, і `{"from":"free","to":"paid"}` цього не
 * пояснює. Розкладка живе в `lib/admin/labels.ts`, разом зі словниками полиць
 * і ролей, тож «було Безкоштовна → стало Платна» збігається з тим, як ці ж
 * значення підписані на решті екранів.
 *
 * 🔴 **Секретів у журналі немає й бути не може** — бекенд туди не кладе ні
 * секретів 2FA, ні конфігурацій каналів, ні вмісту чужих даних. Але сирий дамп
 * невідомого об'єкта — це саме той спосіб, у який колись показали б і те, чого
 * не збиралися: тому виводяться лише скалярні значення, а вкладений об'єкт
 * позначається трикрапкою.
 *
 * ⚠️ **Пошта діяча й цілі беруться з рядка журналу, а не через зв'язок.**
 * Обидва FK — `ON DELETE SET NULL`, і копії знімаються в мить дії саме для
 * того, щоб запис пережив видалення акаунта. Тому посилання на картку
 * ставиться лише коли `target_user_id` ще існує: пошта в рядку лишається, а
 * акаунта за нею вже може не бути.
 */

/** Мить у місцевому часі: журнал читають по хвилинах, секунди тут зайві. */
function moment(iso: string): string {
  return new Date(iso).toLocaleString("uk-UA", { dateStyle: "short", timeStyle: "short" });
}

export function AuditList({
  items,
  /** Чи показувати, над ким дія: у картці акаунта це завжди він сам. */
  showTarget = true,
}: {
  items: AdminAuditRead[];
  showTarget?: boolean;
}) {
  return (
    <ul className="flex flex-col divide-y rounded-xl border">
      {items.map((entry) => {
        const details = detailEntries(entry.details);
        // «Було → стало» — єдина форма, у якій підписи зайві: стрілка вже
        // каже, що це перехід.
        const isTransition =
          details.length === 2 && details[0]?.label === "Було" && details[1]?.label === "Стало";
        return (
          <li key={entry.id} className="flex flex-col gap-1.5 px-4 py-3 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={ACTION_IS_SENSITIVE[entry.action] ? "secondary" : "outline"}>
                {ACTION_LABEL[entry.action]}
              </Badge>
              <span className="text-muted-foreground text-xs tabular-nums">
                {moment(entry.created_at)}
              </span>
              {/*
                Пара «було → стало» показується стрілкою й без підписів — так
                вона читається як речення. Одиночна подробиця (блокування пише
                `{"is_active": false}`) стрілки не має, тож без підпису на
                екрані лишилося б голе значення, яке не називає нічого.
              */}
              {details.length > 0 ? (
                <span className="text-muted-foreground text-xs">
                  {isTransition
                    ? details.map((detail, index) => (
                        <span key={detail.label}>
                          {index > 0 ? " → " : null}
                          <span className="text-foreground">{detail.value}</span>
                        </span>
                      ))
                    : details.map((detail, index) => (
                        <span key={detail.label}>
                          {index > 0 ? ", " : null}
                          {detail.label}: <span className="text-foreground">{detail.value}</span>
                        </span>
                      ))}
                </span>
              ) : null}
            </div>

            <p className="text-muted-foreground text-xs">
              <span className="text-foreground">{entry.actor_email}</span> ({entry.actor_role})
              {/*
                🔴 Три різні стани, а не два. Раніше тут їх було два, і дія
                **без цілі взагалі** (перемикання джерела — вона про сервіс, а
                не про людину) малювалася як «акаунт видалено»: журнал
                стверджував, що хтось когось видалив, хоча нікого не чіпали.
                Тому порожня ціль тепер не домальовує стрілку зовсім.
              */}
              {showTarget && (entry.target_user_id ?? entry.target_user_email ?? null) !== null ? (
                <>
                  {" → "}
                  {entry.target_user_id !== null && entry.target_user_id !== undefined ? (
                    <Link
                      href={adminUserRoute(entry.target_user_id)}
                      className="text-foreground hover:underline"
                    >
                      {entry.target_user_email ?? `#${entry.target_user_id}`}
                    </Link>
                  ) : (
                    // Акаунта вже немає, але пошта в рядку лишилася: журнал
                    // переживає видалення, вести лише нікуди.
                    <span className="text-foreground">{entry.target_user_email}</span>
                  )}
                </>
              ) : null}
              {entry.ip ? <span className="ml-2">з {entry.ip}</span> : null}
            </p>

            {entry.reason ? (
              <p className="border-muted-foreground/30 border-l-2 pl-3 text-sm leading-relaxed">
                {entry.reason}
              </p>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
