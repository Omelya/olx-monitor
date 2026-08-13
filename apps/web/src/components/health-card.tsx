import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { RefreshButton } from "@/components/refresh-button";
import type { ComponentHealth, HealthResult } from "@/lib/api";

const COMPONENT_LABELS: Record<string, string> = {
  database: "PostgreSQL",
  redis: "Redis",
};

function ComponentRow({ name, health }: { name: string; health: ComponentHealth }) {
  const isOk = health.status === "ok";
  return (
    <div className="border-foreground/10 flex items-center justify-between gap-4 border-t py-2 first:border-t-0">
      <span className="font-medium">{COMPONENT_LABELS[name] ?? name}</span>
      <span className="flex items-center gap-2">
        {health.latency_ms !== null && (
          <span className="text-muted-foreground text-xs tabular-nums">{health.latency_ms} мс</span>
        )}
        <Badge variant={isOk ? "default" : "destructive"}>
          {isOk ? "доступний" : (health.error ?? "недоступний")}
        </Badge>
      </span>
    </div>
  );
}

export function HealthCard({ result }: { result: HealthResult }) {
  if (!result.reachable) {
    return (
      <Card className="w-full max-w-xl">
        <CardHeader>
          <CardTitle>Бекенд недоступний</CardTitle>
          <CardDescription>
            Не вдалося достукатися до <code>{result.url}</code>
          </CardDescription>
          <CardAction>
            <RefreshButton />
          </CardAction>
        </CardHeader>
        <CardContent>
          <p className="text-destructive text-sm">{result.error}</p>
          <p className="text-muted-foreground mt-2 text-xs">
            Перевір, що сервіс <code>api</code> піднятий: <code>docker compose ps</code>.
          </p>
        </CardContent>
      </Card>
    );
  }

  const { data, httpStatus, url } = result;
  const isHealthy = data.status === "ok";

  return (
    <Card className="w-full max-w-xl">
      <CardHeader>
        <CardTitle>Стан бекенду</CardTitle>
        <CardDescription>
          <code>GET {url}</code> → HTTP {httpStatus}
        </CardDescription>
        <CardAction>
          <RefreshButton />
        </CardAction>
      </CardHeader>
      <CardContent>
        <div className="mb-3 flex items-center gap-2">
          <Badge variant={isHealthy ? "default" : "destructive"}>
            {isHealthy ? "ok" : "degraded"}
          </Badge>
          <Badge variant="outline">env: {data.environment}</Badge>
          <Badge variant="outline">v{data.version}</Badge>
        </div>
        {Object.entries(data.components).map(([name, health]) => (
          <ComponentRow key={name} name={name} health={health} />
        ))}
      </CardContent>
    </Card>
  );
}
