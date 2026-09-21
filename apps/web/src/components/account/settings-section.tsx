import { InfoHint } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

/**
 * Секція сторінки налаштувань: заголовок, пояснення й вміст.
 *
 * Існує заради того, щоб блоки на цій сторінці (підтвердження пошти, пароль,
 * видалення акаунта) дописувалися одним елементом і виглядали однаково, а не
 * повторювали ту саму розмітку картки з дрібними розбіжностями.
 *
 * `tone="danger"` — для єдиної секції, яка щось забирає. Відрізняється вона
 * рамкою й кольором заголовка, а не червоним фоном на всю картку: людина, яка
 * зайшла змінити пароль, не має думати, що на сторінці щось зламалося. Сигнал
 * потрібен рівно в мить, коли рука тягнеться до кнопки, — і його дає ще й сама
 * кнопка (`variant="destructive"`) та діалог підтвердження.
 *
 * `h2` тут не випадковий: заголовок сторінки — `h1`, тож секції утворюють
 * рівень нижче, і читач із скрінрідером отримує зміст сторінки списком.
 *
 * `description` і `hint` — це різні ролі, а не дві довжини того самого.
 * `description` каже, **що** в секції («код із застосунку на телефоні»), і
 * тримається на екрані. `hint` пояснює наслідки й «а що, якщо» — те, що
 * питають раз і більше не перечитують, — тож живе під значком біля заголовка.
 */
export function SettingsSection({
  title,
  description,
  hint,
  tone = "default",
  children,
}: {
  title: string;
  description?: string;
  /** Пояснення під значком «ⓘ» біля заголовка. Довге й необов'язкове. */
  hint?: React.ReactNode;
  tone?: "default" | "danger";
  children: React.ReactNode;
}) {
  const danger = tone === "danger";
  // `aria-label` перетворює секцію на іменований орієнтир: скрінрідер
  // оголошує «Обліковий запис, область», а не безіменну секцію, і та сама
  // назва стає адресою для тестів (`getByRole("region", { name })`) —
  // замість пошуку тексту по всій сторінці.
  return (
    <section
      aria-label={title}
      className={cn("bg-card rounded-xl border p-4", danger && "border-destructive/30")}
    >
      {/*
        🔴 Підказка — сусід `h2`, а не його вміст: кнопка всередині заголовка
        входить у його доступне ім'я, і секція «Пароль» почала б називатися
        «Пароль Пароль: докладніше» — і для скрінрідера, і для
        `getByRole("heading", { name: "Пароль", exact: true })`.
      */}
      <div className="flex items-center gap-2">
        <h2 className={cn("font-medium", danger && "text-destructive")}>{title}</h2>
        {hint ? <InfoHint label={`${title}: докладніше`}>{hint}</InfoHint> : null}
      </div>
      {description ? <p className="text-muted-foreground mt-1 text-sm">{description}</p> : null}
      <div className="mt-4">{children}</div>
    </section>
  );
}
