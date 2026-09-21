"use client";

import { MailIcon, SendIcon, UnlinkIcon, WebhookIcon, type LucideIcon } from "lucide-react";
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
import { RelativeTime } from "@/components/relative-time";
import type { ChannelDeliveryState, ChannelType, NotificationChannelRead } from "@/lib/api/types";
import { disconnectChannelAction, sendChannelTestAction } from "@/lib/channels/actions";
import { describeDelivery } from "@/lib/channels/delivery-state";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Підключений канал: куди саме шле сервіс, чи він живий, перевірка й
 * від'єднання.
 *
 * Картка одна на всі три канали, бо дії над ними однакові: перевірити й
 * від'єднати. Різниця — у підписах і в поясненні, чому канал вимкнувся: у
 * Telegram це блокування бота, у пошті — остаточна відмова поштового сервера,
 * у вебхука — відповідь приймача «мене більше немає» (410).
 *
 * Вимкнений канал показується так само помітно, як активний, і з поясненням:
 * сам він не гасне, тож про причину треба сказати словами, а не сірою галочкою.
 */

/**
 * Усе, чим канали різняться на цій картці, — в одному місці.
 *
 * Тип — `Record` за `ChannelType` **без** `webpush`, а не вільний об'єкт: новий
 * канал у бекендовому переліку має зламати збірку саме тут. Інакше він мовчки
 * поїхав би у фолбек і намалювався чужими підписами — рівно те, що вже сталося
 * з вебхуком, коли підписи вибирав тернарник.
 */
interface ChannelLabels {
  title: string;
  /** Підпис на кнопці перевірки. Коротший за `testLabel` — той для скрінрідера. */
  testButton: string;
  icon: LucideIcon;
  testLabel: string;
  testSuccess: string;
  disconnectTitle: string;
  disconnectHint: string;
  disconnected: string;
  inactive: string;
}

const LABELS: Record<Exclude<ChannelType, "webpush">, ChannelLabels> = {
  telegram: {
    title: "Telegram",
    testButton: "Тестове повідомлення",
    icon: SendIcon,
    testLabel: "Надіслати тестове повідомлення в Telegram",
    testSuccess: "Тестове повідомлення надіслано — перевірте Telegram",
    disconnectTitle: "Від'єднати Telegram?",
    disconnectHint:
      "Сповіщення про нові оголошення перестануть приходити в чат. Підключити знову можна будь-коли — новим посиланням.",
    disconnected: "Telegram від'єднано",
    inactive:
      "Бот не зміг надіслати повідомлення — найімовірніше, його заблокували в Telegram. Розблокуйте бота й натисніть «Тестове повідомлення»: канал увімкнеться сам.",
  },
  email: {
    title: "Пошта",
    testButton: "Тестовий лист",
    icon: MailIcon,
    testLabel: "Надіслати тестовий лист",
    testSuccess: "Тестовий лист надіслано — перевірте пошту",
    disconnectTitle: "Від'єднати пошту?",
    disconnectHint:
      "Листи про нові оголошення перестануть приходити, а адресу ми забудемо. Підключити знову можна будь-коли — з новим підтвердженням.",
    disconnected: "Пошту від'єднано",
    inactive:
      "Поштовий сервер остаточно відхилив цю адресу, тому канал вимкнено. Перевірте адресу й натисніть «Тестовий лист»: якщо лист дійде, канал увімкнеться сам.",
  },
  webhook: {
    title: "Вебхук",
    testButton: "Тестовий запит",
    icon: WebhookIcon,
    testLabel: "Надіслати тестовий запит на вебхук",
    testSuccess: "Тестовий запит надіслано — перевірте приймач",
    disconnectTitle: "Від'єднати вебхук?",
    disconnectHint:
      "Запити про нові оголошення перестануть приходити на цю адресу, а секрет підпису ми забудемо. Підключити знову можна будь-коли — з новим секретом.",
    disconnected: "Вебхук від'єднано",
    inactive:
      "Приймач відповів, що його більше немає (410), тому канал вимкнено. Перевірте адресу й натисніть «Тестовий запит»: якщо приймач відповість, канал увімкнеться сам.",
  },
};

export function ChannelCard({ channel }: { channel: NotificationChannelRead }) {
  const router = useRouter();
  const [testing, startTest] = useTransition();
  const [disconnecting, startDisconnect] = useTransition();
  const [open, setOpen] = useState(false);

  // Пошук за типом, а не ланцюжок тернарників: саме тернарник колись і зробив
  // би з вебхука «Telegram» — усе, що не `email`, малювалося як Telegram.
  //
  // `webpush` сюди не потрапляє: сторінка каналів віддає push окремому
  // `PushChannel`, бо таких каналів у людини стільки, скільки браузерів, і
  // впізнати серед них поточний уміє лише клієнт. Тому тут він не «канал із
  // іншими підписами», а ознака, що канал приїхав не в ту картку, — і чесніше
  // не намалювати нічого, ніж намалювати його чужими словами.
  if (channel.type === "webpush") {
    return null;
  }
  const labels = LABELS[channel.type];
  const Icon = labels.icon;
  const handleUnauthorized = () => router.replace(`${LOGIN_ROUTE}?reason=expired`);

  const sendTest = () => {
    startTest(async () => {
      const result = await sendChannelTestAction(channel.id);
      if (result.ok) {
        toast.success(labels.testSuccess);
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
      toast.success(labels.disconnected);
    });
  };

  return (
    <div className="bg-card space-y-4 rounded-xl border p-4">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1 space-y-1">
          <h2 className="flex items-center gap-2 leading-snug font-medium">
            {labels.title}
            <Badge variant={channel.is_active ? "secondary" : "destructive"}>
              {channel.is_active ? "Активний" : "Вимкнено"}
            </Badge>
          </h2>
          <p className="text-muted-foreground truncate text-sm">{describe(channel)}</p>
        </div>
      </div>

      {!channel.is_active ? (
        <p className="bg-destructive/5 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
          {labels.inactive}
        </p>
      ) : null}

      <DeliveryState state={channel.last_delivery ?? null} />

      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          onClick={sendTest}
          disabled={testing}
          className="max-sm:flex-1"
          aria-label={labels.testLabel}
        >
          {testing ? <Spinner aria-hidden /> : <Icon aria-hidden data-icon="inline-start" />}
          {testing ? "Надсилаємо…" : labels.testButton}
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
              <AlertDialogTitle>{labels.disconnectTitle}</AlertDialogTitle>
              <AlertDialogDescription>{labels.disconnectHint}</AlertDialogDescription>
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

/**
 * Чим скінчилася остання спроба доставки — «мій приймач живий?».
 *
 * Слова й вибір мітки часу — у `describeDelivery`
 * (`@/lib/channels/delivery-state`), щоб їх можна було перевірити юніт-тестом:
 * тут лишається сама розмітка.
 *
 * Порожньо, поки доставок не було: щойно підключений канал — не поломка, і
 * рядок «стан невідомий» лякав би на порожньому місці.
 */
function DeliveryState({ state }: { state: ChannelDeliveryState | null }) {
  const label = describeDelivery(state);
  if (label === null) {
    return null;
  }
  return (
    <p
      className={`text-xs leading-relaxed ${label.failed ? "text-destructive" : "text-muted-foreground"}`}
      data-testid="channel-delivery-state"
    >
      {label.text} <RelativeTime iso={label.iso} />
      {label.reason ? ` — ${label.reason}` : null}
    </p>
  );
}

/** Куди саме йдуть сповіщення — рядок під заголовком картки. */
function describe(channel: NotificationChannelRead): string {
  if (channel.type === "email") {
    return channel.email ?? "Адреса невідома";
  }
  if (channel.type === "webhook") {
    return channel.webhook_url ?? "Адреса невідома";
  }
  // Голий `telegram_chat_id` людині нічого не каже: це число з API, а не
  // адреса, яку вона десь бачила. Коли імені немає (у чата його може не бути
  // взагалі), чесніше назвати сам факт прив'язки.
  return channel.telegram_username ? `@${channel.telegram_username}` : "Чат у Telegram";
}
