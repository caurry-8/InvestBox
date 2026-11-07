import { execFileSync } from "node:child_process";
import { cpSync, existsSync, lstatSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { createHash } from "node:crypto";
import { build } from "esbuild";
import { packager } from "@electron/packager";
import { assertNoCredentials } from "./credential-audit.mjs";

const desktop = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const root = resolve(desktop, "../..");
if (process.platform !== "win32" || process.arch !== "x64") throw new Error("Build on Windows x64");
const privateTest = process.env.INVESTBOX_PRIVATE_TEST_BUILD === "1";
const familyCandidate = process.env.INVESTBOX_FAMILY_CANDIDATE_BUILD === "1";
if (privateTest && familyCandidate) throw new Error("Choose one build mode");
const includeHistory = privateTest || familyCandidate;
const buildId = new Date().toISOString().replace(/[^0-9]/g, "") + (privateTest ? "-private-test" : familyCandidate ? "-family-candidate" : "");
const work = join(root, ".tmp-desktop-build", buildId);
const shell = join(work, "shell");
const runtime = join(work, "runtime");
const output = join(desktop, "release", buildId);
const seedSource = process.env.INVESTBOX_SEED_SOURCE;
const historySource = process.env.INVESTBOX_TEST_HISTORY_SOURCE;
const historySha = "df81ac172d244cd301e942125a2e811c58b559c7358f2363cb7ffd28b9d689fa";
if (includeHistory && (!historySource || !existsSync(historySource))) throw new Error("Test candidate requires the explicitly approved local history resource");
if (!seedSource || !existsSync(seedSource)) throw new Error("Set INVESTBOX_SEED_SOURCE to an explicit independent database backup");
if (resolve(seedSource).toLowerCase() === resolve(root, "../database/investbox.db").toLowerCase()) throw new Error("Do not package the production database; use an independent backup");
for (const path of [shell, runtime, output]) {
  if (existsSync(path)) throw new Error("Refusing to overwrite a previous build");
  mkdirSync(path, { recursive: true });
}
const ps = join(process.env.SystemRoot || "C:\\Windows", "System32/WindowsPowerShell/v1.0/powershell.exe");
function powershell(script) {
  execFileSync(ps, ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", Buffer.from("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'\n" + script, "utf16le").toString("base64")], { stdio: "inherit", windowsHide: true });
}
const quotePS = (value) => "'" + value.replaceAll("'", "''") + "'";
function npm(args, env = {}) {
  const cli = process.env.npm_execpath;
  if (!cli) throw new Error("Run this builder through npm");
  execFileSync(process.execPath, [cli, ...args], { cwd: root, stdio: "inherit", env: { ...process.env, ...env }, windowsHide: true });
}
console.log("Building shared, API, desktop and production Web…");
npm(["run", "build:shared"]);
npm(["run", "build", "--workspace", "@investbox/api"]);
npm(["run", "build", "--workspace", "@investbox/desktop"]);
npm(["run", "build", "--workspace", "@investbox/web"], { INVESTBOX_DESKTOP_BUILD: "1", NEXT_PUBLIC_API_BASE_URL: "http://localhost:4000", NEXT_TELEMETRY_DISABLED: "1" });

mkdirSync(join(shell, "dist"), { recursive: true });
writeFileSync(join(shell, "package.json"), JSON.stringify({ name: "investbox-desktop", productName: "InvestBox", version: "0.1.0", type: "module", main: "dist/main.js" }));
await build({ entryPoints: [join(desktop, "src/main.ts")], outfile: join(shell, "dist/main.js"), bundle: true, platform: "node", format: "esm", external: ["electron"], target: "node22", sourcemap: false,
  define: { __INVESTBOX_PRIVATE_TEST_BUILD__: JSON.stringify(privateTest), __INVESTBOX_BUILD_ID__: JSON.stringify(buildId) },
  banner: { js: "import { createRequire as __createRequire } from 'node:module'; const require = __createRequire(import.meta.url);" } });
cpSync(join(desktop, "startup.html"), join(shell, "startup.html"));
for (const file of ["updates.html", "updates-renderer.js", "setup.html", "setup-renderer.js"]) cpSync(join(desktop, file), join(shell, file));
cpSync(join(desktop, "dist/update-preload.cjs"), join(shell, "dist/update-preload.cjs"));
cpSync(join(desktop, "dist/setup-preload.cjs"), join(shell, "dist/setup-preload.cjs"));

mkdirSync(join(runtime, "api/dist"), { recursive: true });
await build({ entryPoints: [join(desktop, "runtime/api-entry.mjs")], outfile: join(runtime, "api/dist/index.mjs"), bundle: true, platform: "node", format: "esm", external: ["pg-native"], target: "node22", sourcemap: false,
  banner: { js: "import { createRequire as __createRequire } from 'node:module'; const require = __createRequire(import.meta.url);" } });

const standalone = join(root, "apps/web/.next/standalone");
const safeWebFile = (path) => {
  const name = path.replaceAll("\\", "/");
  return !/(^|\/)\.env(?:[./]|$)|\.(?:map|ts|tsx)$|\.nft\.json$|\/\.next\/(?:trace|trace-build|diagnostics|cache)(?:\/|$)/.test(name);
};
const tracingRoot = JSON.parse(readFileSync(join(root, "apps/web/.next/required-server-files.json"), "utf8")).config.outputFileTracingRoot || root;
const standaloneApp = relative(tracingRoot, join(root, "apps/web"));
if (!standaloneApp || isAbsolute(standaloneApp) || standaloneApp.startsWith("..")) throw new Error("Web app is outside its tracing root");
const appTop = standaloneApp.split(/[\\/]/)[0];
for (const entry of readdirSync(standalone)) {
  if (entry === appTop) continue;
  cpSync(join(standalone, entry), join(runtime, "web", entry), { recursive: true, dereference: true, filter: safeWebFile });
}
cpSync(join(standalone, standaloneApp), join(runtime, "web/apps/web"), { recursive: true, dereference: true, filter: safeWebFile });
cpSync(join(root, "apps/web/.next/static"), join(runtime, "web/apps/web/.next/static"), { recursive: true, filter: safeWebFile });
if (existsSync(join(root, "apps/web/public"))) cpSync(join(root, "apps/web/public"), join(runtime, "web/apps/web/public"), { recursive: true, filter: safeWebFile });
// Standalone config embeds tracing/app source paths. These are build metadata, not runtime inputs.
const spellings = [root, root.replaceAll("\\", "/"), root.replaceAll("\\", "\\\\")];
function walk(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const file = join(directory, entry.name);
    if (lstatSync(file).isSymbolicLink()) throw new Error("Unexpected link in release staging");
    return entry.isDirectory() ? walk(file) : [file];
  });
}
function licenseFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const file = join(directory, entry.name);
    if (lstatSync(file).isSymbolicLink()) return [];
    return entry.isDirectory() ? licenseFiles(file) : /^(?:license|copying|notice)(?:\.[^.]*)?$/i.test(entry.name) ? [file] : [];
  });
}
for (const file of walk(join(runtime, "web"))) {
  if (!/\.(?:json|js)$/.test(file)) continue;
  let content = readFileSync(file, "utf8");
  const original = content;
  for (const spelling of spellings) content = content.replaceAll(spelling, ".");
  if (content !== original) writeFileSync(file, content);
}

mkdirSync(join(runtime, "native"), { recursive: true });
cpSync(join(desktop, "native/supervisor.ps1"), join(runtime, "native/supervisor.ps1"));
powershell(`Add-Type -Path ${quotePS(join(desktop, "native/WindowsJob.cs"))} -OutputAssembly ${quotePS(join(runtime, "native/InvestBox.Job.dll"))}`);

const buildPython = join(root, ".venv-py313/Scripts/python.exe");
if (!existsSync(buildPython)) throw new Error("Prepare root .venv-py313 with declared dev/build requirements; see desktop README");
const seedStaging = join(work, "seed-staging");
execFileSync(buildPython, ["-B", join(desktop, "python/build_seed.py"), "--source-copy", resolve(seedSource), "--output", join(seedStaging, "investbox-seed.db")], {
  cwd: work, env: { ...process.env, PYTHONPATH: join(root, "services/analysis"), PYTHONIOENCODING: "utf-8" }, stdio: "inherit", windowsHide: true,
});
const seedResource = join(work, "seed"); mkdirSync(seedResource);
// Copy exactly the sanitized file and public manifest, never the raw intermediate backup.
for (const file of ["investbox-seed.db", "manifest.json"]) cpSync(join(seedStaging, file), join(seedResource, file), { errorOnExist: true, force: false });
const historyResource = join(work, "history-upgrade");
if (includeHistory) execFileSync(buildPython, ["-B", join(desktop, "python/prepare_history_resource.py"), "--source", resolve(historySource), "--sha256", historySha, "--output", historyResource], {
  cwd: work, env: { ...process.env, PYTHONPATH: join(root, "services/analysis"), PYTHONIOENCODING: "utf-8" }, stdio: "inherit", windowsHide: true,
});
const pythonEntry = privateTest ? join(work, "private_entry.py") : join(desktop, "python/portable_entry.py");
if (privateTest) writeFileSync(pythonEntry, "from private_diagnostics import install\nfrom portable_entry import main\nif __name__ == '__main__':\n    install()\n    main()\n");
const pyArgs = ["-B", "-m", "PyInstaller", "--noconfirm", "--onedir", "--console", "--noupx", "--name", "InvestBox.Analysis", "--distpath", join(work, "python-dist"), "--workpath", join(work, "python-work"), "--specpath", work,
  "--paths", join(root, "services/analysis"), "--paths", join(desktop, "python"), "--collect-submodules", "pypinyin", "--collect-data", "pypinyin", "--collect-submodules", "uvicorn", "--collect-submodules", "app",
  ...["datasource", "screening/data"].flatMap((folder) => readdirSync(join(root, "services/analysis/app", folder)).filter((file) => file.endsWith(".json")).flatMap((file) => ["--add-data", `${join(root, "services/analysis/app", folder, file)};app/${folder}`])),
  pythonEntry];
execFileSync(buildPython, pyArgs, { cwd: work, stdio: "inherit", windowsHide: true });
cpSync(join(work, "python-dist/InvestBox.Analysis"), join(runtime, "analysis"), { recursive: true });
// Data additions are allowlisted public JSON; Python modules stay in the frozen archive.
const freeze = execFileSync(buildPython, ["-m", "pip", "freeze", "--all"], { encoding: "utf8" });
writeFileSync(join(runtime, "python-packages.txt"), freeze);
const licenses = join(runtime, "third-party-licenses");
mkdirSync(licenses);
const basePython = execFileSync(buildPython, ["-c", "import sys; print(sys.base_prefix)"], { encoding: "utf8" }).trim();
if (!existsSync(join(basePython, "LICENSE.txt"))) throw new Error("Python runtime license is missing");
cpSync(join(basePython, "LICENSE.txt"), join(licenses, "PYTHON-LICENSE.txt"));
const pythonPackages = join(root, ".venv-py313/Lib/site-packages");
for (const entry of readdirSync(pythonPackages)) {
  if (!entry.endsWith(".dist-info")) continue;
  for (const file of walk(join(pythonPackages, entry))) {
    if (!/(?:license|copying|notice)/i.test(file.split(/[\\/]/).at(-1))) continue;
    const dest = join(licenses, "python", entry, relative(join(pythonPackages, entry), file));
    mkdirSync(dirname(dest), {recursive:true}); cpSync(file, dest);
  }
}
// Include production package notices (also covers API dependencies bundled into one JS file).
for (const file of licenseFiles(join(root, "node_modules"))) {
  const dest = join(licenses, "node", relative(join(root, "node_modules"), file));
  mkdirSync(dirname(dest), {recursive:true}); cpSync(file, dest);
}
writeFileSync(join(runtime, "build-info.json"), JSON.stringify({ buildId, privateTest, diagnosticScreeningTimeoutMs: privateTest ? 120000 : undefined, baseline: execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim(), electron: "44.7.2", readonly: true, schema: 3, architecture: "win32-x64" }, null, 2));

console.log("Packaging Electron (using its embedded Node runtime)…");
const electronZipDir = join(root, ".tmp-desktop-build/electron-cache");
mkdirSync(electronZipDir, { recursive: true });
const electronZip = join(electronZipDir, "electron-v44.7.2-win32-x64.zip");
if (!existsSync(electronZip)) powershell(`$items = @(Get-ChildItem -LiteralPath ${quotePS(join(root, "node_modules/electron/dist"))} -Force | Select-Object -ExpandProperty FullName); Compress-Archive -LiteralPath $items -DestinationPath ${quotePS(electronZip)}`);
const [release] = await packager({ dir: shell, name: "InvestBox", executableName: "InvestBox", platform: "win32", arch: "x64", electronVersion: "44.7.2", electronZipDir, out: output, asar: false, prune: false, overwrite: false, extraResource: [runtime, seedResource, ...(includeHistory ? [historyResource] : [])] });
cpSync(join(desktop, "PORTABLE-README.md"), join(release, "START-HERE.md"));
if (familyCandidate) {
  writeFileSync(join(release, "START-CANDIDATE.cmd"), `@echo off\r\nstart "" "%~dp0InvestBox.exe" "--user-data-dir=%~dp0..\\InvestBox-CandidateData-${buildId}"\r\n`);
  writeFileSync(join(release, "TEST_GUIDE.md"), `# InvestBox 家庭版候选包（非正式发布）\n\n完整解压后，请运行 START-CANDIDATE.cmd，使用程序目录旁的独立 InvestBox-CandidateData-${buildId} 用户目录。不要直接双击 EXE 测试，直接运行会使用正常家庭版用户目录。旧程序和用户数据不要删除或覆盖。\n\n本包启用正常在线更新入口，首次可不配置 Token，使用本地数据；未配置/网络失败不能视为更新成功。需要真实 Token 时仅通过应用安全输入界面配置；真实接口端到端尚未验收。用户数据、设置及 Token 不随软件升级覆盖。\n\n包含经校验的500日期测试历史资源，合并仅插入缺失记录，保留已有行情和已知缺口告警；不代表全市场行情完整。数据仅供授权家庭测试，不作公开或商业分发。\n\n关闭窗口退出；测试数据保存在上述独立目录。程序退出前不要移动或删除数据目录。未签名，仍待全新 Windows 异机验收。\n`);
}
if (privateTest) {
  const guide = `# InvestBox 私人离线测试候选版\n\n仅供本人测试，不是正式发布版，不用于公开或商业分发。\n\n1. 完整解压到可写目录，双击 InvestBox.exe。不要放入日常用户数据目录。\n2. 首次点击“开始设置”，等待初始化及历史合并（本机约 2 分钟），再点“开始选股”。无需 Token，也不选择数据库。\n3. 程序已固化离线模式，行情请求和 Token 操作均禁用。手动检查也只读取本地数据。\n4. 测试数据固定保存在程序文件夹旁边的 InvestBox-TestData-${buildId} 文件夹；命令行 user-data-dir 参数不能改变此位置。\n5. 使用右上角关闭窗口退出，等待后台服务退出。再次双击会继续使用原测试数据。\n6. 重置测试时，先完全退出，仅删除上述 InvestBox-TestData-${buildId} 文件夹。不要删除或修改 %LOCALAPPDATA%\\InvestBox。\n7. 测试版沿用端口 3000/4000/8000；有其他版本运行时会停止启动，不会复用或终止其服务。\n\n行情覆盖：5568 只股票、2707105 条日线、2024-09-19 至 2026-10-16，共 500 个市场行情日期。新股及缺失行情可能不足 500 根。\n\n已知告警：4 个市场日期存在覆盖告警；758 只股票有历史缺口，其中 26 只需关注近期影响；000407 在 2025 年缺少 10 个日期、原因未知；原有 pct_chg NULL 不填充。\n\n可测试：板块多选、MA120/MACD/NXX/BBI/EXPMA、最近 1～20 个有效交易日数字输入、复制六位代码及前导零。000407 最近 10 个有效交易日不应出现 NXX 金叉。\n\n程序尚未签名，Windows SmartScreen 可能提示。仍待全新 Windows 异机验收。\n`;
  writeFileSync(join(release, "TEST_GUIDE.md"), guide);
  writeFileSync(join(release, "START-HERE.md"), guide);
  const performanceNote = "\n## 私人测试等待预算\n\n本包包含 SQLite mmap 读取优化。实际耗时以本次发行目录中的隔离验收报告为准，不能据此保证所有电脑均达到正式版 15 秒目标。筛选请求保留 120 秒私人诊断等待预算；正式版仍为 15 秒。筛选时请等待，不要连续重复点击。\n";
  for (const file of ["TEST_GUIDE.md", "START-HERE.md"]) writeFileSync(join(release, file), guide + performanceNote);
}

const manifest = [];
for (const file of walk(release)) {
  const name = relative(release, file).replaceAll("\\", "/");
  if (/(^|\/)(?:credentials|update-data)(\/|$)|\.dpapi$/i.test(name)) throw new Error(`Credential/user state prohibited: ${name}`);
  if (name !== "resources/seed/investbox-seed.db" && !(includeHistory && name === "resources/history-upgrade/history.db") && /(^|\/)\.env(?:[./]|$)|\.(?:db|sqlite|sqlite3|db-wal|db-shm|py|pyc|ts|tsx)$|(^|\/)(?:experiments|\.git|\.venv|tests)(\/|$)/i.test(name)) throw new Error(`Prohibited release file: ${name}`);
  const bytes = readFileSync(file);
  assertNoCredentials(name, bytes);
  if (spellings.some((spelling) => bytes.includes(Buffer.from(spelling)))) throw new Error(`Development path detected: ${name}`);
  manifest.push({ path: name, size: bytes.length, sha256: createHash("sha256").update(bytes).digest("hex") });
}
writeFileSync(join(release, "manifest.json"), JSON.stringify({ buildId, privateTest, familyCandidate, offline: privateTest, historySha256: includeHistory ? historySha : undefined, files: manifest, totalBytes: manifest.reduce((sum, file) => sum + file.size, 0), audit: { noEnv: true, noPrivateDatabase: true, sanitizedSeedIncluded: true, credentialConfigurationNotRead: true, credentialPatternScan: true, noDevelopmentPaths: true } }, null, 2));
const zip = join(output, privateTest ? "InvestBox-win-x64-private-test.zip" : "InvestBox-win-x64-portable.zip");
powershell(`Compress-Archive -LiteralPath ${quotePS(release)} -DestinationPath ${quotePS(zip)} -CompressionLevel Optimal`);
if (!privateTest && !familyCandidate) writeFileSync(join(desktop, "release/latest.json"), JSON.stringify({ release, zip, buildId }, null, 2));
console.log(JSON.stringify({ release, zip, buildId, files: manifest.length, totalBytes: manifest.reduce((sum, file) => sum + file.size, 0) }));
