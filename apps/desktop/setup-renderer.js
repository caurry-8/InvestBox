const api = window.investboxSetup;
const element = (id) => document.getElementById(id);
const titles = {welcome:"欢迎使用 InvestBox",preparing:"正在准备数据",token:"设置行情数据",checking:"正在检查行情",ready:"准备完成",error:"暂时无法打开"};
function render(state) {
  document.body.dataset.step = state.step;
  element("title").textContent = titles[state.step];
  element("message").textContent = state.message;
  element("credential").hidden = state.step !== "token";
  element("start").hidden = state.step !== "welcome";
  element("finish").hidden = state.step !== "ready";
  element("retry").hidden = state.step !== "ready" || !state.failed;
  element("change").hidden = state.step !== "ready" || !state.failed;
  element("offline").hidden = state.step !== "ready" || !state.failed;
  element("date").hidden = !state.latest;
  element("date").textContent = `本地最新行情：${state.latest || ""}`;
  element("configured").textContent = state.tokenConfigured ? "Token 已保存" : "Token 未配置";
  element("local").hidden = state.tokenConfigured;
  element("progress").hidden = !["preparing","checking"].includes(state.step);
  if (state.total > 0) { element("progress").max = state.total; element("progress").value = state.completed; }
  else element("progress").removeAttribute("value");
  element("counts").textContent = state.total > 0 ? `${state.completed} / ${state.total}` : "";
}
api.onStatus(render); api.status().then(render);
element("start").onclick = () => { element("start").disabled = true; void api.start(); };
element("finish").onclick = () => { element("finish").disabled = true; void api.finish(); };
element("retry").onclick = () => { void api.retry(); };
element("change").onclick = () => { void api.retry("change"); };
async function credential(action) {
  const token = element("token").value; element("token").value = "";
  element("save").disabled = element("test").disabled = true;
  try { const result = await api[action](token); element("feedback").textContent = result.message; }
  finally { element("save").disabled = element("test").disabled = false; }
}
element("save").onclick = () => { void credential("save"); };
element("test").onclick = () => { void credential("test"); };
element("local").onclick = () => { element("token").value = ""; void api.offline(); };
