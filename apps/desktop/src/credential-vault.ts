import { existsSync, readFileSync, mkdirSync, renameSync, writeFileSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { randomUUID } from "node:crypto";

export interface UserEncryption {
  isEncryptionAvailable(): boolean;
  encryptString(value: string): Buffer;
  decryptString?(value: Buffer): string;
}

// Only the main-process worker launcher can read a token. Never expose this method through IPC.
export class CredentialVault {
  private file: string;
  constructor(private userDir: string, private encryption: UserEncryption, private platform = process.platform) {
    this.file = join(userDir, "credentials", "tushare.dpapi");
  }
  private encryptedBytes(): Buffer | undefined {
    try {
      const bytes = readFileSync(this.file);
      return bytes.length ? bytes : undefined;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
      throw new Error("CREDENTIAL_READ_FAILED");
    }
  }
  configured(): boolean { return this.encryptedBytes() !== undefined; }
  readForWorker(): string {
    const bytes = this.encryptedBytes();
    if (!bytes) throw new Error("CONFIG_NOT_FOUND");
    let value: string;
    try {
      if (this.platform !== "win32" || !this.encryption.isEncryptionAvailable() || !this.encryption.decryptString) throw new Error();
      value = this.encryption.decryptString(bytes);
    } catch { throw new Error("DPAPI_DECRYPT_FAILED"); }
    if (!/^[a-zA-Z0-9]{16,256}$/.test(value)) throw new Error("CREDENTIAL_FORMAT_INVALID");
    return value;
  }
  save(value: unknown): void {
    if (this.platform !== "win32" || !this.encryption.isEncryptionAvailable()) throw new Error("Windows 用户级安全存储不可用，未保存 Token。");
    if (typeof value !== "string" || !/^[a-zA-Z0-9]{16,256}$/.test(value)) throw new Error("Token 格式不正确，未保存。");
    const encrypted = this.encryption.encryptString(value);
    const directory = join(this.userDir, "credentials");
    mkdirSync(directory, { recursive: true });
    const temporary = join(directory, `${randomUUID()}.tmp`);
    writeFileSync(temporary, encrypted, { flag: "wx", mode: 0o600 });
    renameSync(temporary, this.file);
  }
  clear(): void { if (existsSync(this.file)) unlinkSync(this.file); }
}
