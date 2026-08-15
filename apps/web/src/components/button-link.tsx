import type { VariantProps } from "class-variance-authority";
import Link from "next/link";
import type { ComponentProps } from "react";

import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/**
 * Посилання, оформлене як кнопка.
 *
 * Саме `<Link>` зі стилями кнопки, а не `<Button render={<Link/>}>`: Base UI
 * у такій обгортці навішує на `<a>` роль `button`, і посилання перестає бути
 * посиланням — зникає і «відкрити в новій вкладці», і правильне озвучення
 * скрінрідером. Це навігація, тож роль має лишитися `link`.
 */
export function ButtonLink({
  className,
  variant,
  size,
  ...props
}: ComponentProps<typeof Link> & VariantProps<typeof buttonVariants>) {
  return <Link className={cn(buttonVariants({ variant, size }), className)} {...props} />;
}
