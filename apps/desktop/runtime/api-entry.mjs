// Production-only loopback entry; all routes/configuration still come from the existing API.
import { createApp } from "../../api/src/app.ts";
import { closeDatabase } from "../../api/src/db.ts";

const server = createApp().listen(4000, "127.0.0.1", () => console.log("InvestBox API production: http://127.0.0.1:4000"));
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => {
    server.close(() => { void closeDatabase().finally(() => process.exit(0)); });
    server.closeAllConnections();
  });
}
