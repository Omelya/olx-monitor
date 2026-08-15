"use client";

import { CopyIcon, SendIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { createTelegramLinkAction } from "@/lib/channels/actions";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Кнопка «Підключити Telegram».
 *
 * Код прив'язки береться **на натискання**, а не під час рендеру сторінки: він
 * одноразовий і живе кілька хвилин, тож генерувати його на кожне відкриття
 * сторінки означало б гасити той, за яким користувач щойно пішов у Telegram.
 *
 * Посилання відкривається звичайним `<a target="_blank">`, а не `window.open`:
 * так спрацьовує обробник `tg://` на мобільному, і браузер не блокує перехід
 * як спливне вікно.
 */
export function ConnectTelegram({ label = "Підключити Telegram" }: { label?: string }) {
  const router = useRouter();
  const [pending, startTransition] = useTransition();
  const [link, setLink] = useState<{ token: string; url: string | null } | null>(null);

  const request = () => {
    startTransition(async () => {
      const result = await createTelegramLinkAction();
      if (!result.ok) {
        if (result.code === "unauthorized") {
          router.replace(`${LOGIN_ROUTE}?reason=expired`);
          return;
        }
        toast.error(result.message);
        return;
      }
      setLink({ token: result.link.token, url: result.link.deep_link ?? null });
      // Deep link відкриваємо самі лише тоді, коли він є: інакше показуємо код.
      if (result.link.deep_link) {
        window.open(result.link.deep_link, "_blank", "noopener,noreferrer");
      }
    });
  };

  if (link === null) {
    return (
      <Button size="lg" onClick={request} disabled={pending} className="max-sm:w-full">
        {pending ? <Spinner aria-hidden /> : <SendIcon aria-hidden data-icon="inline-start" />}
        {pending ? "Готуємо посилання…" : label}
      </Button>
    );
  }

  return (
    <div className="w-full space-y-3">
      {link.url ? (
        <a
          href={link.url}
          target="_blank"
          rel="noopener noreferrer"
          className="bg-primary text-primary-foreground focus-visible:ring-ring hover:bg-primary/80 flex h-10 w-full items-center justify-center gap-1.5 rounded-lg text-sm font-medium focus-visible:ring-3 focus-visible:outline-none"
        >
          <SendIcon aria-hidden className="size-4" />
          Відкрити бота в Telegram
        </a>
      ) : (
        <TokenFallback token={link.token} />
      )}
      <p className="text-muted-foreground text-sm">
        Підтвердьте прив&apos;язку в чаті з ботом і поверніться сюди.{" "}
        <button
          type="button"
          onClick={() => router.refresh()}
          className="text-foreground underline underline-offset-4"
        >
          Оновити стан
        </button>
      </p>
    </div>
  );
}

/** Коли сервер не знає @username бота, лишається чесний ручний шлях. */
function TokenFallback({ token }: { token: string }) {
  return (
    <div className="space-y-2">
      <p className="text-sm">
        Надішліть боту команду <code className="bg-muted rounded px-1 py-0.5">/start {token}</code>
      </p>
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          void navigator.clipboard
            .writeText(`/start ${token}`)
            .then(() => toast.success("Команду скопійовано"))
            .catch(() => toast.error("Не вдалося скопіювати — виділіть текст вручну"));
        }}
      >
        <CopyIcon aria-hidden data-icon="inline-start" />
        Скопіювати команду
      </Button>
    </div>
  );
}
