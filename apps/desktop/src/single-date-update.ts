import { lstatSync, existsSync } from "node:fs";
import { isAbsolute, resolve, dirname } from "node:path";
import { inside } from "./portable.js";

/** Explicit internal prepare only. Never selects credentials or activates a database. */
export function singleDateOptions(argv: string[], credentialRoot: string): { dataRoot: string; day: string; args: string[] } | undefined {
  const keys = ["--single-date-update", "--update-data-root", "--trade-date"];
  const present = [...keys, "--request-budget", "--credential-root", "--single-date"].some(key => argv.some(a => a === key || a.startsWith(key + "=")));
  if (!present) return undefined;
  const one = (key: string) => {
    const matches = argv.filter(a => a === key || a.startsWith(key + "="));
    if (matches.length !== 1) throw new Error("INVALID_SINGLE_DATE");
    return matches[0].slice(key.length + 1);
  };
  if (one(keys[0]) !== "1" || argv.some(a => ["--user-data-dir", "--update-simulation", "--credential-preflight", "--request-budget", "--credential-root", "--single-date"].some(k => a === k || a.startsWith(k + "=")))) throw new Error("INVALID_SINGLE_DATE");
  const raw = one(keys[1]), day = one(keys[2]);
  if (!isAbsolute(raw) || !/^\d{8}$/.test(day)) throw new Error("INVALID_SINGLE_DATE");
  const iso = `${day.slice(0,4)}-${day.slice(4,6)}-${day.slice(6)}`;
  if (!Number.isFinite(Date.parse(iso)) || new Date(iso).toISOString().slice(0,10) !== iso) throw new Error("INVALID_SINGLE_DATE");
  const dataRoot = resolve(raw);
  if (inside(credentialRoot, dataRoot) || inside(dataRoot, credentialRoot)) throw new Error("UNSAFE_PATH");
  for (let part = dataRoot; ; part = dirname(part)) {
    if (existsSync(part) && lstatSync(part).isSymbolicLink()) throw new Error("UNSAFE_PATH");
    if (dirname(part) === part) break;
  }
  return { dataRoot, day, args: ["--daily-root", dataRoot, "--credential-root", resolve(credentialRoot), "--single-date", day, "--request-budget", "1", "--operation", "prepare", "--token-stdin"] };
}
