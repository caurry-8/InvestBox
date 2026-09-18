/**
 * 错误信息格式化。
 *
 * 单独抽出来是因为 Node 在 `localhost` 同时解析出 IPv4 / IPv6 时，
 * 抛出的是 message 为空的 `AggregateError`（例如 PostgreSQL 或分析服务未启动），
 * 直接取 `error.message` 会得到空字符串，必须递归展开才有可读信息。
 */
export function describeError(error: unknown): string {
  if (error instanceof AggregateError) {
    const details = error.errors.map(describeError).filter((item) => item.length > 0);
    return details.length > 0 ? details.join("; ") : "连接被拒绝";
  }

  if (error instanceof Error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code) {
      return error.message ? `${code}: ${error.message}` : code;
    }
    return error.message || error.name;
  }

  return String(error);
}
