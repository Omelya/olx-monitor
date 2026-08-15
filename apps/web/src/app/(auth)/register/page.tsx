import type { Metadata } from "next";

import { RegisterForm } from "@/components/auth/register-form";

export const metadata: Metadata = { title: "Реєстрація — OLX Monitor" };

export default function RegisterPage() {
  return <RegisterForm />;
}
