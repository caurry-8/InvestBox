import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // monorepo 内的共享包以源码形式存在，需要显式转译。
  transpilePackages: ["@investbox/shared"],

  /**
   * 允许的开发来源主机。
   *
   * Next.js 16 默认只放行 localhost，从 127.0.0.1 访问时其 dev 资源
   * （客户端 bundle、HMR）会被拦截。后果非常隐蔽：页面能打开、
   * 内容也渲染出来了，但**客户端完全没有水合** —— 搜索框能输入却毫无反应，
   * 看起来像业务逻辑坏了。
   *
   * localhost 与 127.0.0.1 都会被人习惯性地用，因此两个都放行。
   * 该配置仅作用于开发环境。
   */
  allowedDevOrigins: ["127.0.0.1", "localhost"],
};

export default nextConfig;
