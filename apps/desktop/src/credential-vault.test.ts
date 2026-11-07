import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { CredentialVault } from "./credential-vault.js";

test("vault only persists encrypted bytes and has no credential readback API", () => {
  const directory = mkdtempSync(join(tmpdir(), "investbox-vault-"));
  const vault = new CredentialVault(directory, { isEncryptionAvailable: () => true, encryptString: () => Buffer.from("fake-encrypted-bytes") }, "win32");
  assert.equal(vault.configured(), false);
  vault.save("syntheticTokenForTestingOnly");
  const bytes = readFileSync(join(directory, "credentials/tushare.dpapi"));
  assert.equal(bytes.includes(Buffer.from("syntheticTokenForTestingOnly")), false);
  assert.equal(vault.configured(), true);
  vault.clear(); assert.equal(vault.configured(), false);
  assert.equal("decrypt" in vault, false);
});

test("plaintext fallback, non-Windows storage and malformed token are rejected", () => {
  const directory = mkdtempSync(join(tmpdir(), "investbox-vault-block-"));
  const unavailable = new CredentialVault(directory, { isEncryptionAvailable: () => false, encryptString: () => { throw new Error("must not encrypt"); } }, "win32");
  assert.throws(() => unavailable.save("syntheticTokenForTestingOnly"), /安全存储不可用/);
  const foreign = new CredentialVault(directory, { isEncryptionAvailable: () => true, encryptString: () => Buffer.alloc(0) }, "linux");
  assert.throws(() => foreign.save("syntheticTokenForTestingOnly"), /安全存储不可用/);
  const vault = new CredentialVault(directory, { isEncryptionAvailable: () => true, encryptString: () => Buffer.alloc(0) }, "win32");
  for (const token of [null, "short", "token\nwithlinebreak", { token: "object" }]) assert.throws(() => vault.save(token), /格式/);
});

test("only main-process worker access decrypts a validated credential", () => {
  const directory = mkdtempSync(join(tmpdir(), "investbox-vault-read-"));
  const vault = new CredentialVault(directory, { isEncryptionAvailable: () => true,
    encryptString: () => Buffer.from("ciphertext"), decryptString: () => "syntheticTokenForTestingOnly" }, "win32");
  assert.throws(() => vault.readForWorker(), /CONFIG_NOT_FOUND/);
  vault.save("syntheticTokenForTestingOnly");
  assert.equal(vault.readForWorker(), "syntheticTokenForTestingOnly");
  assert.equal(readFileSync(join(directory, "credentials/tushare.dpapi")).toString(), "ciphertext");
});

test("credential failures use fixed categories without original exception details", () => {
  const directory = mkdtempSync(join(tmpdir(), "investbox-vault-categories-"));
  const encryption = { isEncryptionAvailable: () => true, encryptString: () => Buffer.from("synthetic"), decryptString: () => { throw new Error("sensitive-path-and-value"); } };
  const vault = new CredentialVault(directory, encryption, "win32");
  assert.throws(() => vault.readForWorker(), {message:"CONFIG_NOT_FOUND"});
  mkdirSync(join(directory,"credentials"));
  writeFileSync(join(directory,"credentials/tushare.dpapi"), "");
  assert.equal(vault.configured(), false);
  writeFileSync(join(directory,"credentials/tushare.dpapi"), "synthetic");
  assert.throws(() => vault.readForWorker(), {message:"DPAPI_DECRYPT_FAILED"});
  const malformed = new CredentialVault(directory, {...encryption, decryptString: () => "invalid!"}, "win32");
  assert.throws(() => malformed.readForWorker(), {message:"CREDENTIAL_FORMAT_INVALID"});
  const blocked = mkdtempSync(join(tmpdir(), "investbox-vault-readfail-"));
  mkdirSync(join(blocked,"credentials/tushare.dpapi"), {recursive:true});
  const unreadable = new CredentialVault(blocked, encryption, "win32");
  assert.throws(() => unreadable.readForWorker(), {message:"CREDENTIAL_READ_FAILED"});
  assert.throws(() => unreadable.configured(), {message:"CREDENTIAL_READ_FAILED"});
  const unavailable = new CredentialVault(directory, {...encryption, isEncryptionAvailable:()=>false}, "win32");
  assert.throws(() => unavailable.readForWorker(), {message:"DPAPI_DECRYPT_FAILED"});
});
