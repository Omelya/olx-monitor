"use client";

import {
  BellIcon,
  BellOffIcon,
  BellRingIcon,
  LockIcon,
  MonitorSmartphoneIcon,
  SettingsIcon,
  ShareIcon,
  SmartphoneIcon,
  UnlinkIcon,
} from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, useTransition } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { InfoHint } from "@/components/ui/tooltip";
import type { NotificationChannelRead } from "@/lib/api/types";
import { BRAND } from "@/lib/brand";
import {
  disconnectChannelAction,
  sendChannelTestAction,
  subscribeWebPushAction,
  unsubscribeWebPushAction,
} from "@/lib/channels/actions";
import { PUSH_IS_TEASER_HINT_LABEL, PUSH_IS_TEASER_NOTE } from "@/lib/channels/what-arrives";
import {
  checkPushSupport,
  describeEndpoint,
  dropSubscription,
  ensureSubscription,
  permissionState,
  readSubscriptionEndpoint,
  requestPermission,
  type PushUnsupportedReason,
} from "@/lib/pwa/push";
import { LOGIN_ROUTE } from "@/lib/routes";

/**
 * Картка «сповіщення в браузері».
 *
 * Вона одна на всі push-канали людини й свідомо не така, як картка Telegram чи
 * пошти: адресат тут — **браузер, у якому зараз відкрита сторінка**, а не
 * акаунт. Тому картка спершу питає сам браузер (чи вміє, чи дозволено, чи вже
 * підписаний) і лише потім звіряє відповідь зі списком каналів із сервера —
 * за `endpoint`.
 *
 * Звідси й решта пристроїв окремим списком унизу: телефон і ноутбук — це два
 * різні канали, і вимкнути телефон із ноутбука має бути можливо (наприклад,
 * коли телефон загубився).
 *
 * ⚠️ **Три стани, які легко переплутати, і в кожного своя відповідь:**
 *
 * * *дозволу ще не питали* (`default`) — показуємо кнопку;
 * * *дозвіл відхилено* (`denied`) — кнопку **не** показуємо взагалі. Браузер
 *   більше ніколи не покаже запит для цього сайту, тож кнопка була б обманом:
 *   натискання не робило б нічого. Замість неї — де саме це вмикається назад;
 * * *push тут неможливий у принципі* — не вміє браузер, немає HTTPS або це
 *   Safari на iOS у вкладці. Останнє окремо: там треба не лагодити, а
 *   встановити застосунок на екран «Додому».
 */

type BrowserState =
  | { status: "checking" }
  | { status: "unavailable"; reason: PushUnsupportedReason }
  | { status: "ready"; permission: NotificationPermission; endpoint: string | null };

export function PushChannel({
  channels,
  publicKey,
  canConnect = true,
}: {
  channels: NotificationChannelRead[];
  publicKey: string | null;
  /**
   * Чи можна **заводити** підписку. `false` — пошту акаунта ще не підтверджено,
   * і бекенд відповість `403` (`VerifiedUser`). Уже підписані пристрої при
   * цьому лишаються керованими: вимкнути телефон, який загубився, має бути
   * можливо й без підтвердження.
   */
  canConnect?: boolean;
}) {
  const router = useRouter();
  const [browser, setBrowser] = useState<BrowserState>({ status: "checking" });
  const [pending, startTransition] = useTransition();

  // Стан браузера читається лише після монтування: на сервері немає ні
  // `navigator`, ні `Notification`, а різниця між серверною та клієнтською
  // розміткою зламала б гідратацію.
  const syncBrowser = useCallback(async () => {
    const support = checkPushSupport();
    if (!support.supported) {
      setBrowser({ status: "unavailable", reason: support.reason });
      return;
    }
    const endpoint = await readSubscriptionEndpoint().catch(() => null);
    setBrowser({ status: "ready", permission: permissionState(), endpoint });
  }, []);

  useEffect(() => {
    void syncBrowser();
  }, [syncBrowser]);

  const endpoint = browser.status === "ready" ? browser.endpoint : null;
  const thisDevice = endpoint ? channels.find((c) => c.webpush_endpoint === endpoint) : undefined;
  const otherDevices = channels.filter((channel) => channel !== thisDevice);

  const handleUnauthorized = () => router.replace(`${LOGIN_ROUTE}?reason=expired`);

  const fail = (result: { code: string; message: string }) => {
    if (result.code === "unauthorized") {
      handleUnauthorized();
      return;
    }
    toast.error(result.message);
  };

  /**
   * Підписати цей браузер.
   *
   * `fresh` — коли підписка протухла й сервер уже вимкнув канал: там треба
   * саме нова підписка, а не повторна відправка мертвого endpoint'а.
   */
  const enable = (options: { fresh?: boolean } = {}) => {
    if (!publicKey) {
      return;
    }
    startTransition(async () => {
      // Запит дозволу — перший, і саме з обробника кліку: браузер показує його
      // тільки у відповідь на дію людини.
      const permission = await requestPermission().catch(() => "denied" as const);
      if (permission !== "granted") {
        setBrowser({ status: "ready", permission, endpoint: null });
        if (permission === "denied") {
          toast.error("Браузер заблокував сповіщення для цього сайту");
        }
        return;
      }

      let subscription;
      try {
        subscription = await ensureSubscription(publicKey, options);
      } catch (error) {
        toast.error(
          error instanceof Error
            ? `Браузер не зміг створити підписку: ${error.message}`
            : "Браузер не зміг створити підписку",
        );
        await syncBrowser();
        return;
      }

      const result = await subscribeWebPushAction(subscription);
      if (!result.ok) {
        fail(result);
        await syncBrowser();
        return;
      }

      // Мертвий канал під старим endpoint'ом лишився б у списку як «вимкнено»
      // й дратував би вічно — прибираємо його тим самим натисканням.
      const stale = thisDevice?.webpush_endpoint;
      if (stale && stale !== subscription.endpoint) {
        await unsubscribeWebPushAction(stale);
      }

      await syncBrowser();
      toast.success("Сповіщення увімкнено — тепер вони приходитимуть у цей браузер");
      router.refresh();
    });
  };

  /** Відписати цей браузер: спершу сервер, потім сам браузер (див. `dropSubscription`). */
  const disable = () => {
    startTransition(async () => {
      if (endpoint) {
        const result = await unsubscribeWebPushAction(endpoint);
        if (!result.ok) {
          fail(result);
          return;
        }
      }
      await dropSubscription().catch(() => null);
      await syncBrowser();
      toast.success("Сповіщення в цьому браузері вимкнено");
      router.refresh();
    });
  };

  const sendTest = (channelId: number) => {
    startTransition(async () => {
      const result = await sendChannelTestAction(channelId);
      if (!result.ok) {
        fail(result);
        return;
      }
      toast.success("Тестове сповіщення надіслано — перевірте шторку сповіщень");
      router.refresh();
    });
  };

  const forget = (channelId: number) => {
    startTransition(async () => {
      const result = await disconnectChannelAction(channelId);
      if (!result.ok) {
        fail(result);
        return;
      }
      toast.success("Пристрій від'єднано");
      router.refresh();
    });
  };

  return (
    <section className="bg-card space-y-4 rounded-xl border p-4">
      <div className="space-y-1">
        {/* Підказка поза `h2` — інакше вона потрапляє в доступне ім'я заголовка. */}
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="flex flex-wrap items-center gap-2 leading-snug font-medium">
            <BellIcon aria-hidden className="size-4" />
            Сповіщення в браузері
            {thisDevice ? (
              <Badge variant={thisDevice.is_active ? "secondary" : "destructive"}>
                {thisDevice.is_active ? "Увімкнено тут" : "Вимкнено"}
              </Badge>
            ) : null}
          </h2>
          <InfoHint label={PUSH_IS_TEASER_HINT_LABEL}>{PUSH_IS_TEASER_NOTE}</InfoHint>
        </div>
        <p className="text-muted-foreground text-sm">
          Короткий сигнал на цьому пристрої — навіть коли вкладка закрита.
        </p>
      </div>

      {publicKey === null ? (
        <NotConfiguredNote />
      ) : (
        <Body
          browser={browser}
          thisDevice={thisDevice}
          pending={pending}
          canConnect={canConnect}
          onEnable={enable}
          onDisable={disable}
          onTest={sendTest}
        />
      )}

      {/* Доки браузер не відповів, свою підписку від чужої не відрізнити — і
          список «інших пристроїв» на мить показав би поточний. */}
      {browser.status !== "checking" && otherDevices.length > 0 ? (
        <OtherDevices
          devices={otherDevices}
          pending={pending}
          onTest={sendTest}
          onForget={forget}
        />
      ) : null}
    </section>
  );
}

/** Головна половина картки — те, що залежить від стану браузера. */
function Body({
  browser,
  thisDevice,
  pending,
  canConnect,
  onEnable,
  onDisable,
  onTest,
}: {
  browser: BrowserState;
  thisDevice: NotificationChannelRead | undefined;
  pending: boolean;
  canConnect: boolean;
  onEnable: (options?: { fresh?: boolean }) => void;
  onDisable: () => void;
  onTest: (channelId: number) => void;
}) {
  if (browser.status === "checking") {
    return (
      <p className="text-muted-foreground text-sm" role="status">
        Перевіряємо, чи вміє цей браузер сповіщення…
      </p>
    );
  }

  if (browser.status === "unavailable") {
    return <Unavailable reason={browser.reason} />;
  }

  if (browser.permission === "denied") {
    return <PermissionDenied />;
  }

  // Підписка є, але сервер її вимкнув — підписка протухла (404/410 від
  // push-сервісу). Полагодити можна лише новою підпискою, тому `fresh`.
  if (thisDevice && !thisDevice.is_active) {
    return (
      <div className="space-y-3">
        <p className="bg-destructive/5 text-muted-foreground rounded-lg px-3 py-2 text-xs leading-relaxed">
          Браузер більше не приймає сповіщення на цьому пристрої, тому канал вимкнено. Так буває,
          коли почистили дані сайту або перевстановили систему. Натисніть «Підписатися заново», і
          сповіщення повернуться.
        </p>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => onEnable({ fresh: true })} disabled={pending}>
            {pending ? (
              <Spinner aria-hidden />
            ) : (
              <BellRingIcon aria-hidden data-icon="inline-start" />
            )}
            {pending ? "Підписуємо…" : "Підписатися заново"}
          </Button>
          <TurnOffButton pending={pending} onDisable={onDisable} />
        </div>
      </div>
    );
  }

  if (thisDevice) {
    return (
      <div className="space-y-3">
        <p className="text-muted-foreground text-sm">
          Цей браузер підписано: {describeEndpoint(thisDevice.webpush_endpoint)}.
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="outline"
            onClick={() => onTest(thisDevice.id)}
            disabled={pending}
            className="max-sm:flex-1"
          >
            {pending ? (
              <Spinner aria-hidden />
            ) : (
              <BellRingIcon aria-hidden data-icon="inline-start" />
            )}
            {pending ? "Надсилаємо…" : "Тестове сповіщення"}
          </Button>
          <TurnOffButton pending={pending} onDisable={onDisable} />
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <Button
        size="lg"
        onClick={() => onEnable()}
        disabled={pending || !canConnect}
        title={canConnect ? undefined : "Спершу підтвердіть пошту акаунта"}
        className="max-sm:w-full"
      >
        {pending ? <Spinner aria-hidden /> : <BellIcon aria-hidden data-icon="inline-start" />}
        {pending ? "Вмикаємо…" : "Увімкнути сповіщення"}
      </Button>
      <p className="text-muted-foreground text-xs leading-relaxed">
        {canConnect ? (
          <>
            Браузер спитає дозвіл. Підписка прив&apos;язана саме до цього браузера — на телефоні її
            треба ввімкнути окремо.
          </>
        ) : (
          <>
            Спершу підтвердіть пошту акаунта — кнопка вище під врізкою веде в налаштування. Дозвіл
            браузера просити зарано: підписку однаково не збережемо.
          </>
        )}
      </p>
    </div>
  );
}

function TurnOffButton({ pending, onDisable }: { pending: boolean; onDisable: () => void }) {
  return (
    <Button
      variant="ghost"
      onClick={onDisable}
      disabled={pending}
      className="text-muted-foreground hover:text-destructive"
    >
      <BellOffIcon aria-hidden data-icon="inline-start" />
      Вимкнути тут
    </Button>
  );
}

/**
 * Дозвіл відхилено.
 *
 * Кнопки тут немає навмисно: `Notification.requestPermission()` після відмови
 * повертає `denied` **не питаючи**, тож кнопка «дозволити» виглядала б
 * зламаною. Єдиний шлях назад — налаштування самого браузера, і сказати про це
 * треба прямо, включно з тим, де вони.
 */
function PermissionDenied() {
  return (
    <div className="space-y-2 rounded-lg border border-dashed px-3 py-3">
      <p className="flex items-center gap-2 text-sm font-medium">
        <LockIcon aria-hidden className="size-4 shrink-0" />
        Браузер заблокував сповіщення для цього сайту
        {/*
          Шляхи в налаштуваннях — під підказкою, а сам факт блокування й те, що
          робити далі, — на видноті. Три браузери по рядку кожен розпиналися на
          пів картки заради однієї людини, якій потрібен саме її рядок.
        */}
        <InfoHint label="Де саме це вмикається в браузері">
          <ul className="list-disc space-y-1 pl-4">
            <li>
              <b>Chrome, Edge:</b> значок <SettingsIcon aria-hidden className="inline size-3" /> або
              замок ліворуч від адреси → «Сповіщення» → «Дозволити».
            </li>
            <li>
              <b>Firefox:</b> замок ліворуч від адреси → «Заблоковано: сповіщення» → прибрати
              блокування.
            </li>
            <li>
              <b>Safari:</b> Налаштування → Сайти → Сповіщення → знайти цей сайт.
            </li>
          </ul>
        </InfoHint>
      </p>
      <p className="text-muted-foreground text-xs leading-relaxed">
        Запит більше не з&apos;явиться — дозвіл треба повернути в налаштуваннях самого браузера, а
        тоді оновити сторінку. Поки що сповіщення можна отримувати в Telegram або на пошту.
      </p>
    </div>
  );
}

/** Push тут неможливий. Три причини — три різні поради. */
function Unavailable({ reason }: { reason: PushUnsupportedReason }) {
  if (reason === "ios-not-installed") {
    return (
      <div className="space-y-2 rounded-lg border border-dashed px-3 py-3">
        <p className="flex items-center gap-2 text-sm font-medium">
          <SmartphoneIcon aria-hidden className="size-4 shrink-0" />
          На iPhone та iPad потрібно спершу встановити застосунок
        </p>
        <p className="text-muted-foreground text-xs leading-relaxed">
          Це обмеження Safari, а не сервісу: push він доставляє лише застосунку, доданому на екран
          «Додому». У вкладці кнопка «увімкнути» не спрацювала б, тому її тут немає.
        </p>
        <ol className="text-muted-foreground list-decimal space-y-1 pl-5 text-xs leading-relaxed">
          <li>
            Натисніть <ShareIcon aria-hidden className="inline size-3" /> «Поділитися» внизу екрана.
          </li>
          <li>Оберіть «На екран «Додому»» → «Додати».</li>
          <li>Відкрийте «{BRAND}» з нової іконки й поверніться на цю сторінку.</li>
        </ol>
        <p className="text-muted-foreground text-xs leading-relaxed">
          До того часу сповіщення можна отримувати в Telegram або на пошту.
        </p>
      </div>
    );
  }

  if (reason === "insecure") {
    return (
      <div className="space-y-2 rounded-lg border border-dashed px-3 py-3">
        <p className="flex items-center gap-2 text-sm font-medium">
          <LockIcon aria-hidden className="size-4 shrink-0" />
          Сторінка відкрита без HTTPS
        </p>
        <p className="text-muted-foreground text-xs leading-relaxed">
          Браузери дозволяють сповіщення лише на захищеному з&apos;єднанні. Відкрийте сайт за
          <code className="bg-muted mx-1 rounded px-1 py-0.5">https://</code>— і кнопка
          з&apos;явиться.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-2 rounded-lg border border-dashed px-3 py-3">
      <p className="flex items-center gap-2 text-sm font-medium">
        <BellOffIcon aria-hidden className="size-4 shrink-0" />
        Цей браузер не вміє показувати сповіщення
      </p>
      <p className="text-muted-foreground text-xs leading-relaxed">
        Спробуйте свіжу версію Chrome, Firefox, Edge або Safari — або отримуйте сповіщення в
        Telegram чи на пошту.
      </p>
    </div>
  );
}

/**
 * Сервер не віддав публічний ключ VAPID.
 *
 * Формулювання навмисно ширше за «ключів немає»: `null` сюди приходить і з 503
 * `webpush_not_configured`, і з будь-якої іншої невдачі запиту. Стверджувати
 * друге як перше означало б інколи брехати — а порада все одно та сама.
 */
function NotConfiguredNote() {
  return (
    <div className="space-y-2 rounded-lg border border-dashed px-3 py-3">
      <p className="flex items-center gap-2 text-sm font-medium">
        <BellOffIcon aria-hidden className="size-4 shrink-0" />
        Сповіщення в браузері недоступні
      </p>
      {/*
        Інструкція для того, хто тримає сервер, — під підказкою: звичайний
        користувач нічого з нею зробити не може, а `make vapid-keys` і `.env`
        на сторінці сповіщень читаються як поломка сервісу. На видноті
        лишається те, що стосується всіх: тут не працює, беріть інший канал.
      */}
      <p className="text-muted-foreground flex items-start gap-1.5 text-xs leading-relaxed">
        <span>
          Сповіщення в браузері зараз увімкнути не вдасться — скористайтеся Telegram або поштою.
        </span>
        <InfoHint label="Чому сповіщення в браузері недоступні" className="mt-0.5">
          Сервер не віддав ключ для підписки — найчастіше це означає, що сервіс запущено без ключів
          VAPID. Якщо сервер ваш: згенеруйте пару командою{" "}
          <code className="bg-muted rounded px-1 py-0.5">make vapid-keys</code>, покладіть її в{" "}
          <code className="bg-muted rounded px-1 py-0.5">.env</code> і перезапустіть API.
        </InfoHint>
      </p>
    </div>
  );
}

/**
 * Решта підписаних браузерів.
 *
 * Потрібні саме тут, а не окремими картками: керувати чужим пристроєм зі свого
 * має бути можливо (телефон загубився), але плутати його зі своїм — ні.
 */
function OtherDevices({
  devices,
  pending,
  onTest,
  onForget,
}: {
  devices: NotificationChannelRead[];
  pending: boolean;
  onTest: (channelId: number) => void;
  onForget: (channelId: number) => void;
}) {
  return (
    <div className="space-y-2 border-t pt-4">
      <h3 className="text-muted-foreground flex items-center gap-2 text-xs font-medium">
        <MonitorSmartphoneIcon aria-hidden className="size-3.5" />
        Інші підписані пристрої
      </h3>
      <ul className="space-y-2">
        {devices.map((device) => (
          <li key={device.id} className="flex flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-sm">
              {describeEndpoint(device.webpush_endpoint)}
            </span>
            {device.is_active ? null : <Badge variant="destructive">Вимкнено</Badge>}
            <Button
              variant="outline"
              size="sm"
              onClick={() => onTest(device.id)}
              disabled={pending}
            >
              Перевірити
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => onForget(device.id)}
              disabled={pending}
              className="text-muted-foreground hover:text-destructive"
              aria-label={`Від'єднати ${describeEndpoint(device.webpush_endpoint)}`}
            >
              <UnlinkIcon aria-hidden />
            </Button>
          </li>
        ))}
      </ul>
    </div>
  );
}
