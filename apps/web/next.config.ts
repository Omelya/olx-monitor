import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Мінімальний runtime-бандл для production-образу (docker/Dockerfile.web).
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
  // Звідки dev-серверу дозволено роздавати `/_next/*`. За замовчуванням це
  // лише localhost, а e2e відкривають застосунок за іменем сервісу в
  // docker-мережі (`http://web:3000`) — тобто «крос-оріджин» з погляду Next.
  // Зараз він на це лише лається, у майбутній мажорній версії обіцяє різати.
  // На production-збірку налаштування не впливає взагалі.
  allowedDevOrigins: ["web"],
};

export default nextConfig;
