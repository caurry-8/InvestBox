import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // monorepo 内的共享包以源码形式存在，需要显式转译。
  transpilePackages: ["@investbox/shared"],
};

export default nextConfig;
