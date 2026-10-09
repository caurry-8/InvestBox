import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { describe, it } from "node:test";

function readAnalysisConfig(overrides: Record<string, string> = {}) {
  return spawnSync(process.execPath, ["--import", "tsx", "--input-type=module", "-e",
    "import { config } from './src/config.ts'; console.log(JSON.stringify({timeoutMs:config.analysis.timeoutMs,runTimeoutMs:config.analysis.runTimeoutMs,parseTimeoutMs:config.analysis.parseTimeoutMs}));",
  ], {
    cwd: new URL("..", import.meta.url),
    env: { ...process.env, ANALYSIS_TIMEOUT_MS: "", ANALYSIS_RUN_TIMEOUT_MS: "", ANALYSIS_PARSE_TIMEOUT_MS: "", ...overrides },
    encoding: "utf8",
  });
}

describe("Analysis 超时配置", () => {
  it("默认预算分别为 5、15、45 秒", () => {
    const result = readAnalysisConfig();
    assert.equal(result.status, 0, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout.trim().split(/\r?\n/).at(-1)!), {
      timeoutMs: 5000, runTimeoutMs: 15000, parseTimeoutMs: 45000,
    });
  });
  it("筛选预算可以独立覆盖", () => {
    const result = readAnalysisConfig({ ANALYSIS_RUN_TIMEOUT_MS: "18000" });
    assert.equal(result.status, 0, result.stderr);
    assert.deepEqual(JSON.parse(result.stdout.trim().split(/\r?\n/).at(-1)!), {
      timeoutMs: 5000, runTimeoutMs: 18000, parseTimeoutMs: 45000,
    });
  });
  it("拒绝非正整数筛选预算", () => {
    for (const value of ["0", "-1", "1.5", "invalid"]) {
      const result = readAnalysisConfig({ ANALYSIS_RUN_TIMEOUT_MS: value });
      assert.notEqual(result.status, 0);
      assert.match(result.stderr, /ANALYSIS_RUN_TIMEOUT_MS 必须是正整数/);
    }
  });
});
