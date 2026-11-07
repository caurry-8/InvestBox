import type { CredentialVault } from "./credential-vault.js";

const credentialErrors = new Set(["CONFIG_NOT_FOUND", "DPAPI_DECRYPT_FAILED", "CREDENTIAL_FORMAT_INVALID", "CREDENTIAL_READ_FAILED"]);

/** Main process only. The callback must use the existing memory-only worker stdin. */
export async function preflightCredential(vault: Pick<CredentialVault, "readForWorker">,
  worker: (stdinData: string) => Promise<{ state?: string }>): Promise<{ state: string }> {
  let secret: string | undefined;
  try {
    secret = vault.readForWorker();
    const result = await worker(secret);
    if (result.state === "CREDENTIAL_OK" || (result.state && credentialErrors.has(result.state))) return { state: result.state };
    return { state: "CREDENTIAL_WORKER_FAILED" };
  } catch (error) {
    const code = error instanceof Error ? error.message : "";
    return { state: credentialErrors.has(code) ? code : "CREDENTIAL_WORKER_FAILED" };
  } finally { secret = undefined; }
}
