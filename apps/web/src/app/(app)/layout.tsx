import { SiteHeader } from "@/components/site-header";
import { apiQuery } from "@/lib/api/server";

/**
 * Каркас авторизованої частини. Доступ стереже middleware — тут лишається
 * тільки показати, під ким зайшли.
 */
export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const me = await apiQuery((client) => client.GET("/me"));

  return (
    <div className="flex min-h-dvh flex-col">
      <SiteHeader email={me.ok ? me.data.email : undefined} />
      <main className="mx-auto w-full max-w-3xl flex-1 px-4 py-6 pb-16">{children}</main>
    </div>
  );
}
