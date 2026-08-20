/**
 * Секція сторінки налаштувань: заголовок, пояснення й вміст.
 *
 * Існує заради того, щоб наступні блоки на цій сторінці (підтвердження пошти,
 * видалення акаунта) дописувалися одним елементом і виглядали однаково, а не
 * повторювали ту саму розмітку картки з дрібними розбіжностями.
 *
 * `h2` тут не випадковий: заголовок сторінки — `h1`, тож секції утворюють
 * рівень нижче, і читач із скрінрідером отримує зміст сторінки списком.
 */
export function SettingsSection({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="bg-card rounded-xl border p-4">
      <h2 className="font-medium">{title}</h2>
      {description ? <p className="text-muted-foreground mt-1 text-sm">{description}</p> : null}
      <div className="mt-4">{children}</div>
    </section>
  );
}
