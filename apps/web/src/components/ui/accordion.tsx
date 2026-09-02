"use client";

import { Accordion as AccordionPrimitive } from "@base-ui/react";
import { ChevronDownIcon } from "lucide-react";

import { cn } from "@/lib/utils";

/**
 * Згортані секції поверх `@base-ui/react`.
 *
 * Обгортка того ж штибу, що й решта в `components/ui`: власної поведінки не
 * додає, лише вигляд і `data-slot` для стилів. Уся клавіатура й `aria-expanded`
 * — від примітиву.
 *
 * ⚠️ Панель **лишається в DOM** згорнутою (`hidden` керує сам примітив, і за
 * замовчуванням він не розмонтовує вміст). Для форми це не деталь, а умова
 * роботи: поля всередині згорнутої секції мають далі бути в `react-hook-form`,
 * інакше згортання секції тихо стирало б те, що людина в неї вписала, а
 * валідація не змогла б показати помилку в невидимому полі.
 */
function Accordion({ className, ...props }: AccordionPrimitive.Root.Props) {
  return (
    <AccordionPrimitive.Root
      data-slot="accordion"
      className={cn("flex w-full flex-col gap-3", className)}
      {...props}
    />
  );
}

function AccordionItem({ className, ...props }: AccordionPrimitive.Item.Props) {
  return (
    <AccordionPrimitive.Item
      data-slot="accordion-item"
      className={cn("bg-card rounded-xl border", className)}
      {...props}
    />
  );
}

/**
 * Заголовок секції: назва, підпис під нею і стрілка стану.
 *
 * `summary` — не прикраса: згорнута секція має сказати, що в ній, інакше
 * єдиний спосіб це дізнатися — розгорнути всі по черзі, а саме від цього
 * акордеон і мав позбавити.
 */
function AccordionTrigger({
  className,
  children,
  summary,
  ...props
}: AccordionPrimitive.Trigger.Props & { summary?: React.ReactNode }) {
  return (
    <AccordionPrimitive.Header data-slot="accordion-header" className="flex">
      <AccordionPrimitive.Trigger
        data-slot="accordion-trigger"
        className={cn(
          "focus-visible:ring-ring flex flex-1 items-center justify-between gap-3 rounded-xl px-4 py-3.5 text-left transition-colors focus-visible:ring-3 focus-visible:outline-none",
          "hover:bg-muted/40 cursor-pointer",
          className,
        )}
        {...props}
      >
        <span className="flex min-w-0 flex-col gap-0.5">
          <span className="leading-none font-medium">{children}</span>
          {summary ? (
            <span className="text-muted-foreground truncate text-xs">{summary}</span>
          ) : null}
        </span>
        <ChevronDownIcon
          aria-hidden
          className="text-muted-foreground size-4 shrink-0 transition-transform duration-200 group-data-panel-open:rotate-180 data-[panel-open]:rotate-180"
        />
      </AccordionPrimitive.Trigger>
    </AccordionPrimitive.Header>
  );
}

function AccordionContent({ className, children, ...props }: AccordionPrimitive.Panel.Props) {
  return (
    <AccordionPrimitive.Panel
      data-slot="accordion-content"
      className={cn(
        "h-(--accordion-panel-height) overflow-hidden transition-[height] duration-200 ease-out data-ending-style:h-0 data-starting-style:h-0",
        className,
      )}
      {...props}
    >
      <div className="border-t px-4 pt-4 pb-4">{children}</div>
    </AccordionPrimitive.Panel>
  );
}

export { Accordion, AccordionItem, AccordionTrigger, AccordionContent };
