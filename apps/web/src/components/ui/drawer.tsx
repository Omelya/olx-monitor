"use client";

import { Drawer as DrawerPrimitive } from "@base-ui/react/drawer";
import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * Висувна панель збоку — обгортка над `Drawer` з Base UI.
 *
 * 🔴 **Нової залежності тут немає й не потрібно.** `@base-ui/react` уже в
 * `package.json` (на ньому стоять `alert-dialog`, `select`, `combobox` і решта
 * примітивів), а `drawer` — його штатна частина, як і `dialog`. Тягнути сюди
 * Radix чи vaul означало б завести другу бібліотеку примітивів заради одного
 * компонента й другий набір правил фокуса в тому самому застосунку.
 *
 * ⚠️ **Чому `Drawer`, а не `Dialog` із `translate-x`.** Доступність тут не
 * косметика: панель мусить тримати фокус усередині, закриватися на `Esc`,
 * блокувати прокрутку сторінки під собою й повертати фокус на кнопку, що її
 * відкрила. `Drawer.Root` із `modal` (за замовчуванням `true`) дає все це
 * готовим і перевіреним; на `Dialog` довелося б домальовувати те саме руками,
 * а на телефоні ще й жест закриття — `swipeDirection` дає його безкоштовно.
 *
 * Свій файл у `ui/`, а не розмітка всередині навігації, — за конвенцією теки:
 * тут лежать примітиви без знання про застосунок, а хто саме поїде в панель,
 * вирішує той, хто її відкриває.
 */
function Drawer({ ...props }: DrawerPrimitive.Root.Props) {
  return <DrawerPrimitive.Root data-slot="drawer" {...props} />;
}

function DrawerTrigger({ ...props }: DrawerPrimitive.Trigger.Props) {
  return <DrawerPrimitive.Trigger data-slot="drawer-trigger" {...props} />;
}

function DrawerPortal({ ...props }: DrawerPrimitive.Portal.Props) {
  return <DrawerPrimitive.Portal data-slot="drawer-portal" {...props} />;
}

function DrawerClose({ ...props }: DrawerPrimitive.Close.Props) {
  return <DrawerPrimitive.Close data-slot="drawer-close" {...props} />;
}

function DrawerOverlay({ className, ...props }: DrawerPrimitive.Backdrop.Props) {
  return (
    <DrawerPrimitive.Backdrop
      data-slot="drawer-overlay"
      className={cn(
        "data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0 fixed inset-0 isolate z-50 bg-black/20 duration-150 supports-backdrop-filter:backdrop-blur-xs",
        className,
      )}
      {...props}
    />
  );
}

/**
 * Сама панель. Їде зліва — `side` лишений параметром, бо примітив однаково
 * вміє обидва боки, а застосунку зараз потрібен лише лівий (навігація).
 *
 * 🔴 **`Drawer.Viewport` обов'язковий, і мовчки його пропустити не вийде.**
 * Base UI без нього пише в консоль помилку й **вимикає дві речі одразу**:
 * жест закриття свайпом і блокування дотикової прокрутки сторінки під
 * панеллю. Друге гірше за перше — без нього палець, проведений по відкритому
 * drawer, прокручує список фільтрів позаду.
 *
 * Розподіл ролей між двома елементами саме такий: позиціонує (`fixed`,
 * прив'язка до краю, повна висота) **viewport**, а `Popup` усередині лише
 * заповнює його й малює тло з рамкою. Класти `fixed` на сам `Popup`, як
 * здається природним, — помилка: тоді viewport лишається порожньою обгорткою
 * нульового розміру й свайп нема за що зачепити.
 */
function DrawerContent({
  className,
  children,
  side = "left",
  ...props
}: DrawerPrimitive.Popup.Props & { side?: "left" | "right" }) {
  return (
    <DrawerPortal>
      <DrawerOverlay />
      <DrawerPrimitive.Viewport
        data-slot="drawer-viewport"
        className={cn(
          "fixed inset-y-0 z-50 flex w-72 max-w-[85vw]",
          side === "left" ? "left-0" : "right-0",
        )}
      >
        <DrawerPrimitive.Popup
          data-slot="drawer-content"
          data-side={side}
          className={cn(
            "bg-background flex w-full flex-col gap-4 overflow-y-auto p-4 shadow-lg transition-transform duration-150 ease-out outline-none",
            side === "left"
              ? "border-r data-closed:-translate-x-full"
              : "border-l data-closed:translate-x-full",
            className,
          )}
          {...props}
        >
          {children}
        </DrawerPrimitive.Popup>
      </DrawerPrimitive.Viewport>
    </DrawerPortal>
  );
}

function DrawerViewport({ ...props }: DrawerPrimitive.Viewport.Props) {
  return <DrawerPrimitive.Viewport data-slot="drawer-viewport" {...props} />;
}

function DrawerHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div data-slot="drawer-header" className={cn("flex flex-col gap-1", className)} {...props} />
  );
}

function DrawerTitle({ className, ...props }: DrawerPrimitive.Title.Props) {
  return (
    <DrawerPrimitive.Title
      data-slot="drawer-title"
      className={cn("font-heading text-base font-medium", className)}
      {...props}
    />
  );
}

function DrawerDescription({ className, ...props }: DrawerPrimitive.Description.Props) {
  return (
    <DrawerPrimitive.Description
      data-slot="drawer-description"
      className={cn("text-muted-foreground text-sm", className)}
      {...props}
    />
  );
}

export {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerOverlay,
  DrawerPortal,
  DrawerTitle,
  DrawerTrigger,
  DrawerViewport,
};
