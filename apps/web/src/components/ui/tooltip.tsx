"use client";

import * as React from "react";
import { InfoIcon } from "lucide-react";
import { Popover as PopoverPrimitive } from "@base-ui/react/popover";

import { cn } from "@/lib/utils";

/**
 * Підказка біля заголовка — пояснення, яке не займає місця на екрані.
 *
 * Обгортка того ж штибу, що й решта в `components/ui`: власної поведінки не
 * додає, лише вигляд і `data-slot`. Позиціювання, `aria-*` і клавіатура — від
 * примітиву.
 *
 * ## 🔴 Чому це `Popover`, а не `Tooltip` із того ж пакета
 *
 * `@base-ui/react/tooltip` відкривається **лише** на hover і focus. На
 * телефоні hover не існує, а focus на непідписаному значку не приходить сам —
 * тобто такий тултіп на тач-екрані недосяжний повністю, і пояснення, сховане
 * за ним, зникає для половини користувачів.
 *
 * `Popover.Trigger` — це справжня кнопка: тап відкриває, `Enter`/`Space`
 * відкривають, `Escape` закриває, фокус повертається на тригер. А
 * `openOnHover` додає зверху ту саму поведінку, якої чекають від тултіпа на
 * десктопі. Один примітив, три способи відкрити.
 *
 * ## Чому тригер обов'язково має підпис
 *
 * `label` — не необов'язкова прикраса: значок «ⓘ» без `aria-label`
 * озвучується скрінрідером як «кнопка», і людина не має жодної підказки, що
 * за нею. Тому підпис — окремий проп, а не щось, про що можна забути.
 */
function Tooltip({ children, ...props }: PopoverPrimitive.Root.Props) {
  return <PopoverPrimitive.Root {...props}>{children}</PopoverPrimitive.Root>;
}

/**
 * Кнопка, що відкриває підказку.
 *
 * `openOnHover` із затримкою — щоб підказка не блимала, коли курсор просто
 * проходить повз. `closeDelay` дає встигнути довести курсор до самої підказки,
 * коли в ній є посилання.
 */
function TooltipTrigger({
  className,
  openOnHover = true,
  delay = 200,
  closeDelay = 100,
  ...props
}: PopoverPrimitive.Trigger.Props) {
  return (
    <PopoverPrimitive.Trigger
      data-slot="tooltip-trigger"
      openOnHover={openOnHover}
      delay={delay}
      closeDelay={closeDelay}
      className={cn(
        "text-muted-foreground hover:text-foreground focus-visible:ring-ring data-popup-open:text-foreground inline-flex shrink-0 cursor-pointer items-center justify-center rounded-full align-middle transition-colors focus-visible:ring-3 focus-visible:outline-none",
        // 🔴 Значок «ⓘ» сам по собі — це ціль розміром 14 px, а мінімум для
        // пальця — 24. Тому область натискання розширена від'ємним відступом:
        // видимий розмір лишається дрібним, дотикальний виростає до потрібного.
        "-m-2 p-2",
        className,
      )}
      {...props}
    />
  );
}

/**
 * Саме пояснення.
 *
 * Ширина обмежена навмисно: довгий абзац в один рядок через увесь екран
 * читається гірше за той самий абзац у колонку. `max-h-(--available-height)`
 * і прокрутка — щоб довге пояснення на низькому екрані не обрізалося мовчки.
 */
function TooltipContent({
  className,
  children,
  side = "top",
  sideOffset = 6,
  align = "center",
  ...props
}: PopoverPrimitive.Popup.Props &
  Pick<PopoverPrimitive.Positioner.Props, "side" | "sideOffset" | "align">) {
  return (
    <PopoverPrimitive.Portal>
      <PopoverPrimitive.Positioner
        side={side}
        sideOffset={sideOffset}
        align={align}
        collisionPadding={8}
        className="isolate z-50"
      >
        <PopoverPrimitive.Popup
          data-slot="tooltip-content"
          className={cn(
            "bg-popover text-popover-foreground ring-foreground/10 data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95 max-h-(--available-height) max-w-72 origin-(--transform-origin) overflow-y-auto rounded-lg px-3 py-2 text-xs leading-relaxed shadow-md ring-1 duration-100",
            className,
          )}
          {...props}
        >
          {children}
        </PopoverPrimitive.Popup>
      </PopoverPrimitive.Positioner>
    </PopoverPrimitive.Portal>
  );
}

/**
 * Найчастіший випадок цілком: значок «ⓘ» біля заголовка з поясненням під ним.
 *
 * Зібраний варіант існує тому, що зібрати його неправильно легко, а правильно
 * — це щоразу ті самі чотири частини й обов'язковий `aria-label`. Там, де
 * потрібен інший тригер (слово, значення, кнопка), лишаються `Tooltip` +
 * `TooltipTrigger` + `TooltipContent` окремо.
 */
function InfoHint({
  label,
  children,
  className,
  side,
  align,
}: {
  /** Підпис тригера для скрінрідера. Обов'язковий: без нього значок німий. */
  label: string;
  /** Саме пояснення. */
  children: React.ReactNode;
  className?: string;
  side?: PopoverPrimitive.Positioner.Props["side"];
  align?: PopoverPrimitive.Positioner.Props["align"];
}) {
  return (
    <Tooltip>
      <TooltipTrigger aria-label={label} className={className}>
        <InfoIcon aria-hidden className="size-3.5" />
      </TooltipTrigger>
      <TooltipContent side={side} align={align}>
        {children}
      </TooltipContent>
    </Tooltip>
  );
}

export { Tooltip, TooltipTrigger, TooltipContent, InfoHint };
