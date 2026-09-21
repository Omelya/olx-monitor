import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { MfaForm } from "@/components/auth/mfa-form";
import { Skeleton } from "@/components/ui/skeleton";
import { readMfaChallenge } from "@/lib/auth/session";
import { pageTitle } from "@/lib/brand";
import { LOGIN_ROUTE } from "@/lib/routes";

export const metadata: Metadata = { title: pageTitle("Підтвердження входу") };

// Сторінка живе рівно доти, доки жива кука челенджа, — кешувати її не можна:
// закешований екран коду показувався б і тому, у кого челендж уже згорів.
export const dynamic = "force-dynamic";

/**
 * Другий крок входу.
 *
 * Перевірка челенджа — **на сервері й до рендеру**: без нього форма не має
 * сенсу, і показати її означало б обіцяти людині вхід, який не завершиться.
 * Куки в RSC читати можна (писати — ні), тож це рівно те місце, де перевірка
 * коштує нуль.
 *
 * ⚠️ Це **не** межа безпеки і не заміна воротареві. Челендж-кука не пускає
 * нікуди — вона лише доводить, що пароль уже вводили; сесію видає бекенд на
 * `POST /auth/login/mfa` після коду. Перевірка тут потрібна для людини, а не
 * для захисту: щоб замість форми, приреченої на 401, вона одразу побачила
 * форму входу.
 */
export default async function MfaPage() {
  if (!(await readMfaChallenge())) {
    redirect(LOGIN_ROUTE);
  }

  return (
    // useSearchParams() усередині форми вимагає межі Suspense — інакше вся
    // сторінка змушено рендериться на клієнті.
    <Suspense fallback={<Skeleton className="h-72 w-full rounded-xl" />}>
      <MfaForm />
    </Suspense>
  );
}
