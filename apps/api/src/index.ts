import { createApp } from "./app.js";
import { SERVICE_VERSION, config } from "./config.js";
import { closeDatabase } from "./db.js";

const app = createApp();

const server = app.listen(config.port, () => {
  console.log(
    `[api] InvestBox API v${SERVICE_VERSION} 已启动（${config.env}）：http://localhost:${config.port}`,
  );
  console.log(`[api] 健康检查：http://localhost:${config.port}/health`);
});

/** 优雅退出：先停止接收新连接，再释放数据库连接池。 */
function shutdown(signal: NodeJS.Signals): void {
  console.log(`[api] 收到 ${signal}，正在关闭服务…`);

  server.close(() => {
    void closeDatabase().finally(() => {
      console.log("[api] 服务已关闭");
      process.exit(0);
    });
  });

  // 关闭保持中的 keep-alive 连接，避免退出流程被长时间挂起。
  server.closeAllConnections();
}

for (const signal of ["SIGINT", "SIGTERM"] as const) {
  process.on(signal, () => {
    shutdown(signal);
  });
}
