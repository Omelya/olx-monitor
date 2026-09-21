import type { Metadata } from "next";

import { RegisterForm } from "@/components/auth/register-form";
import { pageTitle } from "@/lib/brand";

export const metadata: Metadata = { title: pageTitle("Реєстрація") };

export default function RegisterPage() {
  return <RegisterForm />;
}
