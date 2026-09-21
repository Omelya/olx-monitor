import type { Metadata } from "next";

import { ChangePasswordForm } from "@/components/account/change-password-form";
import { DeleteAccount } from "@/components/account/delete-account";
import { EmailVerification } from "@/components/account/email-verification";
import { PlanSummary } from "@/components/account/plan-summary";
import { SettingsSection } from "@/components/account/settings-section";
import { TwoFactor } from "@/components/account/two-factor";
import { InfoNote } from "@/components/info-note";
import { readMe } from "@/lib/auth/me";
import { readMfaStatus } from "@/lib/auth/mfa";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Налаштування") };

// Сторінка показує стан акаунта (пошта та її підтвердження), і той змінюється
// поза цією сторінкою — зокрема на публічній `/email/verify`, яку відкривають
// із листа, часто з іншого пристрою. Кешувати не можна.
export const dynamic = "force-dynamic";

/**
 * Налаштування облікового запису.
 *
 * Сторінка свідомо зібрана з **секцій** (`SettingsSection`) — так і видалення
 * акаунта лягло окремим блоком, не торкнувшись верстки сусідів.
 *
 * Видалення стоїть **останнім** і виглядає інакше за решту (`tone="danger"`):
 * це єдина дія на сторінці, яка щось забирає, і випадково натиснути її по
 * дорозі до зміни пароля не має бути можливості. У шапці його немає навмисно —
 * там і так п'ять розділів, а запас ширини від'ємний (див.
 * `apps/web/README.md`).
 *
 * Профіль читаємо через `readMe()` — він у `React.cache()`, і layout уже зробив
 * цей запит, тож зайвого оберту до API тут немає.
 *
 * Двофакторна автентифікація стоїть одразу після пароля, і це не абищо: це
 * другий (і сильніший) спосіб захистити той самий вхід, тож людина, яка
 * прийшла сюди «зміцнити акаунт», бачить обидва варіанти поруч, а не в різних
 * кінцях сторінки.
 *
 * Секція «Ваша полиця» показує **числа цієї людини** з того самого профілю, а
 * сітку обох полиць — окрема публічна сторінка `/plans`, куди веде посилання
 * звідси. Свого пункту в шапці вона не отримала з тієї ж причини, що й
 * видалення акаунта: запас ширини там від'ємний (`apps/web/README.md`).
 */
export default async function SettingsPage() {
  // Обидва запити паралельно: вони незалежні, а сторінка `force-dynamic`, тож
  // послідовні `await` просто додали б один оберт до API в час відповіді.
  const [profile, mfaStatus] = await Promise.all([readMe(), readMfaStatus()]);
  const email = profile?.email;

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
        title="Ваша полиця"
        description="Межі, які діють для вашого акаунта просто зараз."
      >
        <PlanSummary profile={profile ?? undefined} />
      </SettingsSection>

      <SettingsSection
        title="Підтвердження пошти"
        description="Доводить, що скринька ваша. Без цього не створюються фільтри й канали сповіщень."
      >
        <EmailVerification email={email} verifiedAt={profile?.emailVerifiedAt ?? null} />
      </SettingsSection>

      <SettingsSection
        title="Пароль"
        description="Зміна пароля розлогінює всі інші пристрої — цей лишається в сесії."
      >
        <ChangePasswordForm />
      </SettingsSection>

      <SettingsSection
        title="Двофакторна автентифікація"
        description="Другий крок при вході: код із застосунку на телефоні."
      >
        <TwoFactor status={mfaStatus} email={email} />
      </SettingsSection>

      <InfoNote>
        Якщо ви підозрюєте, що пароль хтось дізнався, змініть його: усі токени, видані раніше,
        одразу перестають працювати — і в браузерах, і в застосунку на телефоні. Це стосується й тих
        сесій, які ви не можете закрити самі.
      </InfoNote>

      <SettingsSection
        tone="danger"
        title="Видалення акаунта"
        description="Незворотна дія — але не одразу: два тижні на те, щоб передумати."
      >
        <DeleteAccount />
      </SettingsSection>
    </div>
  );
}
