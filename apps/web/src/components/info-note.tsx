import { InfoIcon } from "lucide-react";

/** Пояснювальна врізка — там, де поле саме себе не пояснює. */
export function InfoNote({ children }: { children: React.ReactNode }) {
  return (
    <p className="bg-muted/60 text-muted-foreground flex items-start gap-2 rounded-lg px-3 py-2 text-xs leading-relaxed">
      <InfoIcon aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  );
}
