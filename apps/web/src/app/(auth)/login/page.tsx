import type { Metadata } from "next";
import { Suspense } from "react";

import { LoginForm } from "@/components/auth/login-form";
import { Skeleton } from "@/components/ui/skeleton";

export const metadata: Metadata = { title: "Вхід — OLX Monitor" };

export default function LoginPage() {
  return (
    // useSearchParams() усередині форми вимагає межі Suspense — інакше вся
    // сторінка змушено рендериться на клієнті.
    <Suspense fallback={<Skeleton className="h-72 w-full rounded-xl" />}>
      <LoginForm />
    </Suspense>
  );
}
