import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";

import { RegisterServiceWorker } from "@/components/pwa/register-service-worker";
import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "@/components/ui/sonner";
import { BRAND } from "@/lib/brand";

import "./globals.css";

// Імена змінних мають збігатися з `@theme inline` у globals.css (--font-sans / --font-mono).
const geistSans = Geist({
  variable: "--font-sans",
  subsets: ["latin", "cyrillic"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin", "cyrillic"],
});

const fontVariables = `${geistSans.variable} ${geistMono.variable}`;

export const metadata: Metadata = {
  title: BRAND,
  description: "Моніторинг оголошень OLX за вашими фільтрами",
  applicationName: BRAND,
  // ⚠️ iOS не читає `manifest.webmanifest` — ні назви, ні іконки, ні
  // `display: standalone`. Усе це там задається мета-тегами, і без них
  // «Додати на екран Додому» дає закладку в Safari, а не застосунок. Для
  // push це критично: iOS доставляє його **лише** встановленій PWA.
  appleWebApp: {
    capable: true,
    title: BRAND,
    statusBarStyle: "default",
  },
  icons: {
    // Іконку для екрана «Додому» iOS теж бере тільки звідси.
    apple: "/icons/apple-touch-icon.png",
  },
};

export const viewport: Viewport = {
  // Користуватися будуть переважно з телефона, тож масштабування лишаємо
  // доступним (заборона зумування — це бар'єр для людей зі слабким зором).
  width: "device-width",
  initialScale: 1,
  // Колір системних панелей у встановленій PWA. Два записи, а не один із
  // маніфесту: маніфест не вміє `prefers-color-scheme`, і з єдиним білим
  // значенням темна тема отримала б білу смугу над своїм темним екраном.
  // Значення — це `--background` із globals.css: світла oklch(1 0 0) і темна
  // oklch(0.145 0 0).
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#ffffff" },
    { media: "(prefers-color-scheme: dark)", color: "#0a0a0a" },
  ],
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    // suppressHydrationWarning — next-themes дописує class="dark" до <html>
    // ще до гідратації, і React інакше сваритиметься на розбіжність.
    <html lang="uk" className={fontVariables} suppressHydrationWarning>
      <body className="bg-background text-foreground min-h-dvh antialiased">
        <ThemeProvider
          attribute="class"
          defaultTheme="system"
          enableSystem
          disableTransitionOnChange
        >
          {children}
          {/* Знизу, а не згори: на телефоні верхні тости накривають шапку. */}
          <Toaster position="bottom-center" />
          <RegisterServiceWorker />
        </ThemeProvider>
      </body>
    </html>
  );
}
