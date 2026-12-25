// Checks every allowedVersions value in the given Renovate config files.
// renovate-config-validator accepts some broken values, such as a regular expression without the closing slash, and
// Renovate then stops in every repository that extends the file.
import { readFileSync } from "node:fs";

// The rules here always use regular expressions, so a version or a range is reported as well.
function problem(value) {
  const match = /^!?\/(.*)\/i?$/.exec(value);
  if (!match) return "is not a regular expression in the /.../ or !/.../ form";
  // Renovate fills in templates such as {{major}} before it compiles the expression
  const regex = match[1].replace(/{{\w+}}/g, "1");
  // RE2, the engine that Renovate uses, has neither lookaround nor backreferences
  if (/\(\?<?[=!]|\\[1-9]/.test(regex)) return "uses lookaround or a backreference";
  try {
    new RegExp(regex);
  } catch (error) {
    return error.message;
  }
}

function* allowedVersions(node) {
  if (node === null || typeof node !== "object") return;
  if ("allowedVersions" in node) yield node.allowedVersions;
  for (const child of Object.values(node)) yield* allowedVersions(child);
}

for (const file of process.argv.slice(2)) {
  for (const value of allowedVersions(JSON.parse(readFileSync(file, "utf8")))) {
    const message = problem(value);
    if (message) {
      console.log(`::error file=${file}::allowedVersions ${JSON.stringify(value)} ${message}`);
      process.exitCode = 1;
    }
  }
}
