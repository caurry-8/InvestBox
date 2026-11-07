// Scan release resources only. Never open developer .env or credential stores.
export function assertNoCredentials(name, bytes) {
  if (/(^|\/)\.env(?:[./]|$)|(^|\/)(?:credentials|\.npmrc|\.pypirc|\.netrc|id_rsa)(\/|$)|\.dpapi$/i.test(name)) {
    throw new Error("Credential configuration prohibited in release");
  }
  if (/-----BEGIN (?:RSA |EC |ENCRYPTED )?PRIVATE KEY-----/.test(bytes.toString("utf8"))) {
    throw new Error("Private key prohibited in release; no value logged");
  }
  const code = /\.(?:js|mjs|cjs|exe|dll|pyd|bin|pak|asar|dat)$/i.test(name);
  // Code/binaries contain identifier assignments (including Electron's embedded JS).
  // A named literal is suspicious; a variable reference is not a credential value.
  const assignment = code
    ? /\b(?:TUSHARE_TOKEN|LLM_API_KEY|API_SECRET|PASSWORD)["']?\s*[:=]\s*["'][a-zA-Z0-9_-]{16,}["']/i
    : /\b(?:TUSHARE_TOKEN|LLM_API_KEY|API_SECRET|PASSWORD)["']?\s*[:=]\s*["']?[a-zA-Z0-9_-]{16,}/i;
  if (assignment.test(bytes.toString("utf8"))) {
    throw new Error("Credential-shaped value detected in release; no value logged");
  }
}
