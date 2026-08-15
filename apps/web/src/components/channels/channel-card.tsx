"use client";

import { SendIcon, UnlinkIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, useTransition } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Spinner } from "@/components/ui/spinner";
import type { NotificationChannelRead } from "@/lib/api/types";
import { disconnectChannelAction, sendChannelTestAction } from "@/lib/channels/actions";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Підключений канал: куди саме шле бот, чи він живий, перевірка й від'єднання.
 *
 * Вимкнений канал показується так само помітно, як активний, і з поясненням:
 * єдина причина, чому він гасне сам, — користувач заблокував бота, і про це
 * треба сказати словами, а не сірою галочкою.
 */
export function ChannelCard({ channel }: { channel: NotificationChannelRead }) {
  const router = useRouter();
  const [testing, startTest] = useTransition();
  const [disconnecting, startDisconnect] = useTransition();
  const [open, setOpen] = useState(false);

  const handleUnauthorized = () => router.replace(`${LOGIN_ROUTE}?reason=expired`);

  const sendTest = () => {
    startTest(async () => {
      const result = await sendChannelTestAction(channel.id);
      if (result.ok) {
        toast.success("Тестове повідомлення надіслано — перевірте Telegram");
        return;
      }
      if (result.code === "unauthorized") {
        handleUnauthorized();
        return;
      }
      toast.error(result.message);
    });
  };

  const disconnect = () => {
    startDisconnect(async () => {
      const result = await disconnectChannelAction(channel.id);
      if (!result.ok) {
        if (result.code === "unauthorized") {
          handleUnauthorized();
          return;
        }
        toast.error(result.message);
        return;
      }
      setOpen(false);
      toast.success("Telegram від'єднано");
    });
  };

  return (
    <div className="bg-card space-y-4 rounded-xl border p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1 space-y-1">
          <h2 className="flex items-center gap-2 leading-snug font-medium">
            Telegram
            <Badge variant={channel.is_active ? "secondary" : "destructive"}>
              {channel.is_active ? "Активний" : "Вимкнено"}
            </Badge>
          </h2>
          <p className="text-muted-foreground truncate text-sm">
            {channel.telegram_username
              ? `@${channel.telegram_username}`
              : `Чат ${channel.telegram_chat_id ?? "—"}`}
          </p>
        </div>
      </div>

      {!channel.is_active ? (
        <p className="bg-destructive/5 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
          Бот не зміг надіслати повідомлення — найімовірніше, його заблокували в Telegram.
          Розблокуйте бота й натисніть «Тестове повідомлення»: канал увімкнеться сам.
        </p>
      ) : null}

      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          onClick={sendTest}
          disabled={testing}
          className="max-sm:flex-1"
          aria-label="Надіслати тестове повідомлення в Telegram"
        >
          {testing ? <Spinner aria-hidden /> : <SendIcon aria-hidden data-icon="inline-start" />}
          {testing ? "Надсилаємо…" : "Тестове повідомлення"}
        </Button>

        <AlertDialog open={open} onOpenChange={setOpen}>
          <AlertDialogTrigger
            render={
              <Button variant="ghost" className="text-muted-foreground hover:text-destructive">
                <UnlinkIcon aria-hidden data-icon="inline-start" />
                Від&apos;єднати
              </Button>
            }
          />
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>Від&apos;єднати Telegram?</AlertDialogTitle>
              <AlertDialogDescription>
                Сповіщення про нові оголошення перестануть приходити. Підключити знову можна
                будь-коли — новим посиланням.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={disconnecting}>Скасувати</AlertDialogCancel>
              <AlertDialogAction
                variant="destructive"
                onClick={disconnect}
                disabled={disconnecting}
              >
                {disconnecting ? <Spinner aria-hidden /> : null}
                {disconnecting ? "Від'єднуємо…" : "Від'єднати"}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </div>
    </div>
  );
}
