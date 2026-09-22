import {
  BellRingIcon,
  CarFrontIcon,
  ClockIcon,
  HistoryIcon,
  SearchIcon,
  SendIcon,
} from "lucide-react";
import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { ButtonLink } from "@/components/button-link";
import { LandingShell } from "@/components/landing/landing-shell";
import { readSession } from "@/lib/auth/session";
import { BRAND } from "@/lib/brand";
import { isTokenUsable } from "@/lib/auth/tokens";
import { FILTERS_ROUTE, LOGIN_ROUTE, PLANS_ROUTE, REGISTER_ROUTE } from "@/lib/routes";

const TITLE = `${BRAND} — моніторинг оголошень за вашими умовами`;
const DESCRIPTION =
  "Сервіс цілодобово стежить за оголошеннями за вашими умовами й повідомляє, щойно " +
  "з'явилося нове або впала ціна. Telegram, пошта, push і вебхуки. Для авто — звірка " +
  "з реєстром МВС за VIN.";

export const metadata: Metadata = {
  // Без суфікса «— Знайдо», на відміну від решти сторінок: це головна
  // сторінка сервісу, і назва в заголовку вже є.
  title: TITLE,
  description: DESCRIPTION,
  openGraph: {
    title: TITLE,
    description: DESCRIPTION,
    type: "website",
    locale: "uk_UA",
    siteName: BRAND,
  },
};

/**
 * Публічне обличчя сервісу.
 *
 * Корінь відповідає двом різним людям, і це навмисно одна сторінка, а не дві:
 * гість бачить лендінг, авторизований їде в застосунок. Маршрут у
 * `PUBLIC_ROUTES`, тож воротар сюди не втручається взагалі — рішення про
 * редірект лишається тут (див. докстрінг `PUBLIC_ROUTES`).
 *
 * 🔴 **«Авторизований» тут визначається по куках, без походу в `/me`.** Так
 * само, як на публічних тарифах (`plans/page.tsx`): `readMe()` ходить через
 * `apiQuery`, а той на мертвій сесії робить `redirect("/login")` — і лендінг
 * перетворився б на форму входу рівно для тих гостей, заради яких його й
 * зробили. Питання тут дешевше, ніж там: треба знати не «хто це», а лише «чи
 * є куди його відпустити».
 *
 * ⚠️ Refresh-кука перевіряється **разом** з access-токеном, і без неї людина з
 * протухлим access-ом побачила б лендінг замість свого застосунку. Оновити
 * пару тут неможливо (під час рендеру RSC куки не пишуться, а middleware на
 * публічні маршрути не заходить), але редірект на `/filters` і не потребує
 * свіжого токена: той маршрут уже захищений, і воротар дорогою оновить пару
 * сам. Помилитися тут не страшно в жодний бік — гість із чужою кукою просто
 * поїде на `/filters`, а звідти воротар поверне його на `/login`.
 */
export default async function HomePage() {
  const { accessToken, refreshToken } = await readSession();
  if (isTokenUsable(accessToken) || refreshToken) {
    redirect(FILTERS_ROUTE);
  }

  return (
    <LandingShell>
      <div className="space-y-20 sm:space-y-24">
        <Hero />
        <Features />
        <VehicleCheck />
        <Plans />
        <CallToAction />
      </div>
    </LandingShell>
  );
}

function Hero() {
  return (
    <section className="space-y-6">
      <h1 className="font-heading text-3xl font-semibold tracking-tight text-balance sm:text-5xl">
        Знаходьте потрібне оголошення першими
      </h1>
      <p className="text-muted-foreground max-w-2xl text-lg text-pretty">
        {BRAND} стежить за майданчиками оголошень замість вас: ви описуєте, що шукаєте, а сервіс
        цілодобово перевіряє видачу й надсилає сповіщення, щойно з&apos;явилося нове оголошення або
        впала ціна. Авто, телефони, нерухомість, речі — будь-яка категорія.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <ButtonLink href={REGISTER_ROUTE} size="lg">
          Зареєструватися
        </ButtonLink>
        <ButtonLink href={LOGIN_ROUTE} variant="ghost" size="lg">
          Увійти
        </ButtonLink>
      </div>
      <p className="text-muted-foreground text-sm">Безкоштовний тариф — без оплати й без картки.</p>
    </section>
  );
}

/**
 * Можливості — рівно ті, що є в коді.
 *
 * Кожен пункт відповідає чомусь справжньому: умови пошуку — `FilterParams`,
 * канали — чотири значення `ChannelType`, історія й стеження — `watches` та
 * `listing_snapshots`. Чисел полиць тут немає навмисно: вони приходять із
 * `GET /plans` і на статичній сторінці зачерствіли б (та сама доктрина, що в
 * `lib/plans/contract.ts`).
 */
const FEATURES = [
  {
    icon: SearchIcon,
    title: "Точний пошук за вашими умовами",
    text: "Категорія, регіон, місто й радіус, діапазон ціни у гривні, доларі чи євро, стан і тип продавця. Плюс атрибути самої категорії — пробіг, рік, об'єм двигуна. Слова-виключення відсіюють те, що видача підкидає даремно.",
  },
  {
    icon: BellRingIcon,
    title: "Сповіщення про те, що справді важливо",
    text: "Нове оголошення за вашими умовами, зниження ціни від заданого порога у відсотках або гривнях, а також ціна, помітно нижча за типову в цьому сегменті.",
  },
  {
    icon: SendIcon,
    title: "Чотири канали доставки",
    text: "Telegram, електронна пошта, push у браузері та вебхук у вашу систему. Можна ввімкнути кілька одночасно — сповіщення піде в кожен. Вебхук доступний на платному тарифі.",
  },
  {
    icon: HistoryIcon,
    title: "Історія оголошення",
    text: "Сервіс запам'ятовує ціну, заголовок і опис під час кожної перевірки, тож видно, як оголошення змінювалося, а не лише яким воно є зараз.",
  },
  {
    icon: ClockIcon,
    title: "Стеження за конкретним оголошенням",
    text: "Сподобалося одне — відстежуйте саме його: зміну ціни в будь-який бік, правки в тексті, зняття з публікації й повернення. Можна задати цільову ціну й дочекатися, коли опуститься нижче неї.",
  },
];

function Features() {
  return (
    <section className="space-y-8" aria-labelledby="features-heading">
      <h2
        id="features-heading"
        className="font-heading text-2xl font-semibold tracking-tight sm:text-3xl"
      >
        Що вміє сервіс
      </h2>
      <ul className="grid gap-4 sm:grid-cols-2">
        {FEATURES.map(({ icon: Icon, title, text }) => (
          <li key={title} className="bg-card rounded-xl border p-5">
            <Icon aria-hidden className="text-primary size-5" />
            <h3 className="font-heading mt-3 font-medium">{title}</h3>
            <p className="text-muted-foreground mt-2 text-sm text-pretty">{text}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

/**
 * Перевірка авто — перевага для однієї категорії, а не суть продукту.
 *
 * 🔴 Формулювання тут вивірені по `services/vehicle_report.py`, і послабити їх
 * не можна. `not_found` у реєстрі **не означає «авто чисте»**: МВС веде дії
 * лише з 2021 року. Аукціонний блок узагалі не обіцяємо як дані — сховище
 * наповнюється вручну, і порожньо там буде для більшості VIN-ів (джерело
 * віддає 403, див. `services/bidfax_import.py`). Тому про аукціони сказано
 * «якщо лот у нас є», а не «показуємо аукціонну історію».
 *
 * Останній абзац подає ці ж межі як перевагу («показуємо джерело даних, а не
 * вердикт»), але **усі три застереження лишаються на місці**: VIN є приблизно
 * у чверті оголошень, реєстр починається з 2021 року, лоти є не для кожного
 * авто. Переписати це на «перевіримо за всіма реєстрами» не можна — це була б
 * обіцянка, якої код не виконує.
 */
function VehicleCheck() {
  return (
    <section
      className="bg-muted/40 dark:bg-muted/20 space-y-6 rounded-2xl border p-6 sm:p-8"
      aria-labelledby="vehicle-heading"
    >
      <CarFrontIcon aria-hidden className="text-primary size-6" />
      <div className="space-y-3">
        <h2
          id="vehicle-heading"
          className="font-heading text-2xl font-semibold tracking-tight sm:text-3xl"
        >
          Для авто — ще й перевірка за VIN
        </h2>
        <p className="text-muted-foreground max-w-2xl text-pretty">
          Якщо продавець указав VIN, сервіс сам звіряє оголошення з відкритими реєстрами — окремо
          питати нічого не треба.
        </p>
      </div>
      <ul className="text-muted-foreground grid gap-3 text-sm sm:grid-cols-3">
        <li className="bg-background rounded-xl border p-4">
          <span className="text-foreground font-medium">Реєстр МВС</span>
          <p className="mt-1 text-pretty">
            Ланцюжок реєстраційних дій із 2021 року й звірка заявлених характеристик — марки, року,
            об&apos;єму — з тим, що записано в реєстрі.
          </p>
        </li>
        <li className="bg-background rounded-xl border p-4">
          <span className="text-foreground font-medium">База розшуку</span>
          <p className="mt-1 text-pretty">
            Звірка з переліком Нацполіції за повним збігом VIN — щоб не звинуватити чесного продавця
            через випадковий збіг.
          </p>
        </li>
        <li className="bg-background rounded-xl border p-4">
          <span className="text-foreground font-medium">Аукціони США</span>
          <p className="mt-1 text-pretty">
            Якщо лот із Copart чи IAAI у нас є — дата продажу, пошкодження й пробіг у милях.
          </p>
        </li>
      </ul>
      <p className="text-muted-foreground max-w-2xl text-sm text-pretty">
        Ви бачите джерело кожного факту й межі перевірки — без вдавання всезнайства: VIN указаний
        приблизно в чверті оголошень, реєстр МВС веде дії лише з 2021 року, а аукціонні лоти є
        далеко не для кожного авто. Тому відсутність записів сервіс показує саме як «ми цього не
        знаємо», а не як «з авто все гаразд», — щоб ви ухвалювали рішення на фактах.
      </p>
    </section>
  );
}

function Plans() {
  return (
    <section className="space-y-6" aria-labelledby="plans-heading">
      <h2
        id="plans-heading"
        className="font-heading text-2xl font-semibold tracking-tight sm:text-3xl"
      >
        Тарифи
      </h2>
      <p className="text-muted-foreground max-w-2xl text-pretty">
        Два тарифи — безкоштовний і платний. Різняться кількістю активних фільтрів і стежень, тим,
        як часто дозволено перевіряти видачу, і доступом до вебхуків. Самі числа й актуальне
        порівняння — на сторінці тарифів.
      </p>
      <ButtonLink href={PLANS_ROUTE} variant="outline">
        Порівняти тарифи
      </ButtonLink>
    </section>
  );
}

function CallToAction() {
  return (
    <section
      className="bg-card space-y-5 rounded-2xl border p-6 text-center sm:p-10"
      aria-labelledby="cta-heading"
    >
      <h2
        id="cta-heading"
        className="font-heading text-2xl font-semibold tracking-tight text-balance sm:text-3xl"
      >
        Почніть із одного фільтра
      </h2>
      <p className="text-muted-foreground mx-auto max-w-xl text-pretty">
        Опишіть, що шукаєте, підключіть Telegram або пошту — і більше не доведеться оновлювати
        видачу вручну.
      </p>
      <ButtonLink href={REGISTER_ROUTE} size="lg">
        Зареєструватися
      </ButtonLink>
    </section>
  );
}
