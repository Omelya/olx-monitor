import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";

import { ThemeProvider } from "@/components/theme-provider";
import { Toaster } from "@/components/ui/sonner";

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
  title: "OLX Monitor",
  description: "Моніторинг оголошень OLX за вашими фільтрами",
};

export const viewport: Viewport = {
  // Користуватися будуть переважно з телефона, тож масштабування лишаємо
  // доступним (заборона зумування — це бар'єр для людей зі слабким зором).
  width: "device-width",
  initialScale: 1,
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
        </ThemeProvider>
      </body>
    </html>
  );
}
