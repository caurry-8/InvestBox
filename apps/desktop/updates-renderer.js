/* Runs only in the local, sandboxed data-status window. No remote content or credentials readback. */
const api = window.investboxUpdates;
const byId = (id) => document.getElementById(id);
function render(value) {
  const status = value.status;
  byId("mode").textContent = value.offline ? "私人离线测试 · 行情更新和 Token 功能已禁用" : status.simulation ? "模拟验收模式 · 仅使用隔离合成数据库" : status.live ? "每日 A 股行情" : "当前使用本地已有数据";
  for (const name of ["token", "save", "test", "clear"]) byId(name).disabled = !!value.offline;
  byId("latest").textContent = status.latestDate || "暂无可用行情日期";
  byId("status").textContent = value.displayMessage || status.message;
  byId("status").dataset.phase = status.phase;
  byId("check").disabled = status.busy || status.phase === "rollback_failed";
  byId("check").textContent = status.phase === "rollback_failed" ? "需关闭后重新打开" : status.phase === "failed" ? "重试检查" : "检查更新";
  byId("progress").hidden = !status.busy;
  if (status.total > 0) {
    byId("progress").max = status.total;
    byId("progress").value = status.completed;
  } else byId("progress").removeAttribute("value");
  byId("counts").textContent = status.total ? `已检查 ${status.completed} / ${status.total} 个候选日期` : "";
  byId("configured").textContent = value.tokenConfigured ? "已配置（不回显 Token）" : "未配置";
}
api.onStatus(render);
api.status().then(render);
byId("check").addEventListener("click", () => { void api.check(); });
byId("save").addEventListener("click", async () => {
  const token = byId("token").value;
  byId("token").value = "";
  const result = await api.saveToken(token);
  byId("credential-message").textContent = result.message;
  render(await api.status());
});
byId("clear").addEventListener("click", async () => {
  byId("token").value = "";
  const result = await api.clearToken();
  byId("credential-message").textContent = result.message;
  render(await api.status());
});
byId("test").addEventListener("click", async () => {
  byId("test").disabled = true;
  try { byId("credential-message").textContent = (await api.testToken()).message; }
  finally { byId("test").disabled = false; }
});
