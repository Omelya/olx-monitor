"use client";

import { MenuIcon } from "lucide-react";
import { useState } from "react";

import { SectionNav } from "@/components/section-nav";
import { Button } from "@/components/ui/button";
import {
  Drawer,
  DrawerContent,
  DrawerHeader,
  DrawerTitle,
  DrawerTrigger,
} from "@/components/ui/drawer";
import { BRAND } from "@/lib/brand";

/**
 * Мобільна навігація: кнопка-гамбургер у шапці й висувна панель із розділами.
 *
 * Показується лише до `lg` (`lg:hidden`) — від 1024px ті самі розділи стоять у
 * постійному sidebar, і друга точка входу до них була б зайвою.
 *
 * Чому drawer, а не п'ять іконок у рядку шапки, як було: на телефоні підписи
 * не вміщалися, і від навігації лишалися п'ять однакових піктограм — щоб
 * дізнатися, куди веде кожна, треба було в неї тицьнути. У панелі ширина не
 * дефіцитна, тож кожен розділ має підпис, як і на ПК.
 *
 * 🔴 **Клік по розділу закриває панель.** Next робить перехід на клієнті, і
 * без `onNavigate` панель лишилася б розкритою над новою сторінкою — людина
 * натиснула «Історія», а бачить ту саму навігацію. Стан тут контрольований
 * рівно заради цього: `Drawer` сам по собі закривається на `Esc`, кліку по
 * підкладці й свайпі, але про перехід усередині застосунку він не знає.
 *
 * Фокус-трап, блокування прокрутки під панеллю, повернення фокуса на
 * гамбургер після закриття й `Esc` дає `Drawer` із Base UI (`modal` за
 * замовчуванням) — руками тут нічого з цього не дописано, і саме тому взято
 * готовий примітив, а не `Dialog` із зсувом.
 */
export function NavDrawer({ admin = false }: { admin?: boolean }) {
  const [open, setOpen] = useState(false);

  return (
    <Drawer open={open} onOpenChange={setOpen} swipeDirection="left">
      <DrawerTrigger
        render={
          <Button variant="ghost" size="icon" aria-label="Відкрити меню" className="lg:hidden" />
        }
      >
        <MenuIcon aria-hidden />
      </DrawerTrigger>
      <DrawerContent side="left">
        {/*
         * Заголовок панелі — не прикраса, а її доступне ім'я: `Drawer.Title`
         * стає `aria-labelledby` для діалогу, і без нього скрінрідер оголосив
         * би просто «діалог». Назва сервісу тут доречніша за слово «Меню»:
         * панель відкривається на весь екран, і це єдине місце, де на
         * телефоні видно, у якому застосунку ти взагалі є.
         */}
        <DrawerHeader>
          <DrawerTitle>{BRAND}</DrawerTitle>
        </DrawerHeader>
        <SectionNav admin={admin} label="Розділи (меню)" onNavigate={() => setOpen(false)} />
      </DrawerContent>
    </Drawer>
  );
}
