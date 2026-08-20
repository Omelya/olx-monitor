import type { Metadata } from "next";

import { ChangePasswordForm } from "@/components/account/change-password-form";
import { SettingsSection } from "@/components/account/settings-section";
import { InfoNote } from "@/components/info-note";
import { readAccountEmail } from "@/lib/auth/me";

export const metadata: Metadata = { title: "Налаштування — OLX Monitor" };

// Сторінка показує стан акаунта (пошта, а згодом — її підтвердження), і той
// змінюється поза цією сторінкою. Кешувати не можна.
export const dynamic = "force-dynamic";

/**
 * Налаштування облікового запису.
 *
 * Сторінка свідомо зібрана з **секцій** (`SettingsSection`), а не з одного
 * блока: сюди дописуватимуться підтвердження пошти й видалення акаунта, і кожне
 * має лягти окремою секцією, не торкаючись верстки сусідів.
 *
 * Пошту читаємо через `readMe()` — він у `React.cache()`, і layout уже зробив
 * цей запит, тож зайвого оберту до API тут немає.
 */
export default async function SettingsPage() {
  const email = await readAccountEmail();

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Налаштування</h1>
        <p className="text-muted-foreground text-sm">Обліковий запис і доступ до нього.</p>
      </div>

      <SettingsSection
        title="Обліковий запис"
        description="Адреса, якою ви входите. Змінити її поки не можна."
      >
        <dl className="text-sm">
          <dt className="text-muted-foreground">Email</dt>
          <dd className="mt-0.5 font-medium break-all">{email ?? "—"}</dd>
        </dl>
      </SettingsSection>

      <SettingsSection
        title="Пароль"
        description="Зміна пароля розлогінює всі інші пристрої — цей лишається в сесії."
      >
        <ChangePasswordForm />
      </SettingsSection>

      <InfoNote>
        Якщо ви підозрюєте, що пароль хтось дізнався, змініть його: усі токени, видані раніше,
        одразу перестають працювати — і в браузерах, і в застосунку на телефоні. Це стосується й тих
        сесій, які ви не можете закрити самі.
      </InfoNote>
    </div>
  );
}
