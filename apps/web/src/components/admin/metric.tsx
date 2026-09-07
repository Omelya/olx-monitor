import { Card, CardContent } from "@/components/ui/card";
import type { MetricValue } from "@/lib/admin/overview";

/**
 * Одне число дашборда: значення, підпис і пояснення, що воно означає.
 *
 * 🔴 **Підпис обов'язковий, пояснення — теж.** Дашборд із голих цифр не
 * діагностує нічого: «17» не відповідає ні на що, поки не сказано, що це
 * фільтри, які дозріли до опитування, і що знаменник поруч. Тексти пояснень
 * беруться з `description` полів схеми — вони написані рівно для цього місця.
 *
 * 🔴 **`null` показується як «невідомо», а не як нуль.** Це головне правило
 * цього екрана. Бекенд віддає 200 із `null` у частині полів, коли Redis не
 * відповів, — а нуль вільних слотів і «не знаємо, скільки їх» ведуть до
 * протилежних дій. Намалювати `0` замість прочерку означало б збрехати людині
 * саме тоді, коли вона прийшла розбиратися з поломкою.
 */
export function Metric({
  label,
  value,
  hint,
  format = (v: number) => v.toLocaleString("uk-UA"),
}: {
  label: string;
  value: MetricValue | number;
  /** Пояснення з `description` поля схеми — що це число означає. */
  hint: string;
  format?: (value: number) => string;
}) {
  const resolved: MetricValue = typeof value === "number" ? { known: true, value } : value;

  return (
    <div className="flex flex-col gap-1">
      <dt className="text-muted-foreground text-xs font-medium">{label}</dt>
      <dd className="font-heading text-2xl tabular-nums">
        {resolved.known ? (
          format(resolved.value)
        ) : (
          // `title` несе причину: «Redis не відповів» і «походів не було» —
          // різні діагнози, і плутати їх не можна, хоч виглядають однаково.
          <span className="text-muted-foreground text-base" title={resolved.reason}>
            невідомо
          </span>
        )}
      </dd>
      <p className="text-muted-foreground text-xs leading-relaxed">
        {resolved.known ? hint : resolved.reason}
      </p>
    </div>
  );
}

/** Група метрик під спільним заголовком — одна з чотирьох на екрані. */
export function MetricGroup({
  title,
  description,
  children,
  action,
}: {
  title: string;
  description: string;
  children: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <Card>
      <CardContent className="flex flex-col gap-5 pt-6">
        <div className="flex items-start justify-between gap-4">
          <div className="flex flex-col gap-1">
            <h2 className="font-heading text-base font-medium">{title}</h2>
            <p className="text-muted-foreground text-xs leading-relaxed">{description}</p>
          </div>
          {action}
        </div>
        <dl className="grid gap-x-6 gap-y-5 sm:grid-cols-2 lg:grid-cols-4">{children}</dl>
      </CardContent>
    </Card>
  );
}
