import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");
const launcher = fileURLToPath(new URL("../packaging/snap/launch-cfvigil", import.meta.url));

test("Snap credential adapter is opt-in and checked separately from native delivery", () => {
  const cargo = read("apps/desktop/src-tauri/Cargo.toml");
  const main = read("apps/desktop/src-tauri/src/main.rs");
  const checks = read(".github/workflows/checks.yml");
  assert.match(cargo, /snap-portal = \["dep:libsecret"\]/);
  assert.match(cargo, /libsecret = \{[^}]*optional = true/);
  assert.doesNotMatch(cargo, /default\s*=\s*\[[^\]]*snap-portal/);
  assert.match(main, /#\[cfg\(not\(any\(feature = "snap-portal", feature = "flatpak-portal"\)\)\)\]\s*fn token_entry/);
  assert.match(main, /#\[cfg\(all\(feature = "snap-portal", target_os = "linux"\)\)\]\s*mod snap_portal/);
  assert.match(checks, /cargo test --locked -p cfvigil --features snap-portal snap_portal::tests/);
  for (const path of [".github/workflows/package-candidate.yml", ".github/workflows/windows-candidate.yml"]) {
    assert.doesNotMatch(read(path), /snap-portal/);
  }
  const release = read(".github/workflows/protected-release.yml").replace(/\r\n/g, "\n");
  assertSnapWorkflow(release);
  assertSnapWorkflow(release.replace(/\n/g, "\r\n"));
});

function assertSnapWorkflow(workflow) {
  const release = workflow.replace(/\r\n/g, "\n");
  const snapStart = release.indexOf("\n  snap:\n");
  const gateStart = release.indexOf("\n  build-gate:\n", snapStart);
  assert.ok(snapStart > 0 && gateStart > snapStart);
  assert.doesNotMatch(release.slice(0, snapStart) + release.slice(gateStart), /snap-portal/);
  assert.match(release.slice(snapStart, gateStart), /cargo build --release --locked -p cfvigil --features snap-portal/);
}

test("Snap workflow boundary check rejects missing or reordered jobs in LF and CRLF", () => {
  const release = read(".github/workflows/protected-release.yml").replace(/\r\n/g, "\n");
  const malformed = [
    release.replace("\n  snap:\n", "\n  missing-snap:\n"),
    release.replace("\n  build-gate:\n", "\n  missing-build-gate:\n"),
    release.replace(/\n  (snap|build-gate):\n/g, (_, name) =>
      `\n  ${name === "snap" ? "build-gate" : "snap"}:\n`),
  ];
  for (const fixture of malformed) {
    assert.throws(() => assertSnapWorkflow(fixture), { code: "ERR_ASSERTION" });
    assert.throws(() => assertSnapWorkflow(fixture.replace(/\n/g, "\r\n")), { code: "ERR_ASSERTION" });
  }
});

test("Snap launcher isolates credentials and preserves explicit arguments", { skip: process.platform === "win32" }, () => {
  const root = mkdtempSync(join(tmpdir(), "cfvigil-portal-launch-"));
  try {
    const snap = join(root, "snap");
    const common = join(root, "common");
    const userData = join(root, "revision");
    mkdirSync(join(snap, "usr", "bin"), { recursive: true });
    const target = join(snap, "usr", "bin", "cfvigil");
    writeFileSync(target, '#!/bin/sh\n[ "$SECRET_BACKEND" = file ] && [ "$HOME" = "$SNAP_USER_DATA" ] && [ "$XDG_CONFIG_HOME" = "$SNAP_USER_DATA/.config" ] && [ "$XDG_DATA_HOME" = "$SNAP_USER_COMMON/.local/share" ] && [ -z "${SECRET_FILE_TEST_PASSWORD+x}" ] && [ -z "${SECRET_FILE_TEST_PATH+x}" ] && [ "$#" = 2 ] && [ "$1" = "argument with spaces" ] && [ "$2" = "--fixture" ]\n', { mode: 0o700 });
    const env = {
      PATH: process.env.PATH,
      SNAP_NAME: "cfvigil", SNAP: snap, SNAP_USER_COMMON: common, SNAP_USER_DATA: userData,
      HOME: join(root, "other"), XDG_CONFIG_HOME: join(root, "other"),
      SECRET_BACKEND: "service", XDG_DATA_HOME: join(root, "other"),
      SECRET_FILE_TEST_PASSWORD: "synthetic-fixture", SECRET_FILE_TEST_PATH: join(root, "other"),
    };
    assert.equal(spawnSync(launcher, ["argument with spaces", "--fixture"], { env }).status, 0);
    for (const override of [{ SNAP_NAME: "other" }, { SNAP: "relative" }, { SNAP_USER_COMMON: "" }, { SNAP_USER_DATA: "" }, { SNAP_USER_DATA: "relative" }]) {
      assert.notEqual(spawnSync(launcher, [], { env: { ...env, ...override } }).status, 0);
    }
  } finally { rmSync(root, { recursive: true, force: false }); }
});
