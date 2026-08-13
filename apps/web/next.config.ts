import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Мінімальний runtime-бандл для production-образу (docker/Dockerfile.web).
  output: "standalone",
  reactStrictMode: true,
  poweredByHeader: false,
};

export default nextConfig;
