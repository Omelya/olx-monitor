import { HistoryIcon, PlusIcon, RadarIcon, SearchXIcon, SendIcon } from "lucide-react";
import Link from "next/link";

import { ButtonLink } from "@/components/button-link";
import { ConnectTelegram } from "@/components/channels/connect-telegram";
import { FILTERS_ROUTE, HISTORY_ROUTE, NEW_FILTER_ROUTE } from "@/lib/routes";

/**
 * Порожня історія — це майже завжди не «нічого немає», а «щось іще не
 * зроблено». Тому станів тут чотири, і кожен пояснює саме свою причину:
 *
 * * вибірка звужена фільтрами — просто нічого не підійшло;
 * * жодного фільтра — шукати нема чого;
 * * Telegram не підключений — сповіщення нікуди не йдуть, і історія
 *   заповнюватиметься лише невдалими спробами;
 * * усе налаштовано — фільтри просто ще нічого не знайшли.
 */
export function HistoryEmptyState({
  narrowed,
  hasFilters,
  hasChannel,
}: {
  narrowed: boolean;
  hasFilters: boolean;
  hasChannel: boolean;
}) {
  if (narrowed) {
    return (
      <Shell icon={<SearchXIcon aria-hidden className="text-muted-foreground size-10" />}>
        <Heading>Нічого не підійшло</Heading>
        <Text>
          За цими умовами сповіщень немає. Спробуйте зняти фільтри — можливо, потрібне лежить в
          іншому зрізі.
        </Text>
        <ButtonLink size="lg" variant="outline" href={HISTORY_ROUTE}>
          Показати всю історію
        </ButtonLink>
      </Shell>
    );
  }

  if (!hasFilters) {
    return (
      <Shell icon={<RadarIcon aria-hidden className="text-muted-foreground size-10" />}>
        <Heading>Історія почнеться з фільтра</Heading>
        <Text>
          Тут з&apos;являтиметься все, що ми вам надсилали, — і що з тими оголошеннями стало потім:
          які ще продаються, які зняли, де змінилася ціна. Але спершу потрібен фільтр, за яким
          шукати.
        </Text>
        <ButtonLink size="lg" href={NEW_FILTER_ROUTE}>
          <PlusIcon aria-hidden data-icon="inline-start" />
          Створити перший фільтр
        </ButtonLink>
      </Shell>
    );
  }

  if (!hasChannel) {
    return (
      <Shell icon={<SendIcon aria-hidden className="text-muted-foreground size-10" />}>
        <Heading>Надсилати поки нікуди</Heading>
        <Text>
          Фільтри працюють, але Telegram ще не підключений — і кожна знахідка одразу позначається як
          недоставлена. Підключіть канал, і історія почне заповнюватися надісланими оголошеннями.
        </Text>
        <ConnectTelegram />
      </Shell>
    );
  }

  return (
    <Shell icon={<HistoryIcon aria-hidden className="text-muted-foreground size-10" />}>
      <Heading>Поки що нічого не знайшлося</Heading>
      <Text>
        Фільтри перевіряються за розкладом, і щойно з&apos;явиться перше підхоже оголошення, воно
        прилетить у Telegram і залишиться тут. Перевірити, що і як часто шукається, можна в{" "}
        <Link href={FILTERS_ROUTE} className="text-foreground font-medium underline">
          списку фільтрів
        </Link>
        .
      </Text>
    </Shell>
  );
}

function Shell({ icon, children }: { icon: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-4 rounded-xl border border-dashed px-6 py-14 text-center">
      {icon}
      {children}
    </div>
  );
}

function Heading({ children }: { children: React.ReactNode }) {
  return <h2 className="font-heading text-lg font-medium">{children}</h2>;
}

function Text({ children }: { children: React.ReactNode }) {
  return <p className="text-muted-foreground mx-auto max-w-md text-sm">{children}</p>;
}
