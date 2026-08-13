import { HealthCard } from "@/components/health-card";
import { fetchHealth } from "@/lib/api";

// Сторінка-заглушка має показувати актуальний стан, а не збірковий кеш.
export const dynamic = "force-dynamic";

export default async function Home() {
  const health = await fetchHealth();

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col items-center justify-center gap-8 px-6 py-16">
      <header className="w-full max-w-xl space-y-2">
        <h1 className="font-heading text-3xl font-semibold tracking-tight">OLX Monitor</h1>
        <p className="text-muted-foreground text-sm">
          Каркас монорепо. Ця сторінка робить серверний запит до{" "}
          <code className="bg-muted rounded px-1 py-0.5">GET /health</code> бекенду — якщо нижче
          видно статус PostgreSQL і Redis, ланцюг web → api → (postgres, redis) працює.
        </p>
      </header>

      <HealthCard result={health} />
    </main>
  );
}
