import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {ACTIVE_LOCALES, catalogs, diagnosticText} from "../apps/desktop/ui/localization.mjs";

const read = path => readFileSync(new URL("../" + path, import.meta.url), "utf8");

test("Flatpak feature is separate, never native by default, and uses the existing checked portal vault", () => {
  const cargo = read("apps/desktop/src-tauri/Cargo.toml");
  const main = read("apps/desktop/src-tauri/src/main.rs");
  const checks = read(".github/workflows/checks.yml");
  const vault = read("apps/desktop/src-tauri/src/portal_vault.rs");
  const flatpak = read("apps/desktop/src-tauri/src/flatpak_portal.rs");
  const snap = read("apps/desktop/src-tauri/src/snap_portal.rs");
  assert.match(cargo, /flatpak-portal = \["dep:libsecret", "dep:zbus", "dep:futures-util"\]/);
  assert.doesNotMatch(cargo, /default\s*=\s*\[[^\]]*flatpak-portal/);
  assert.match(main, /#\[cfg\(all\(feature = "snap-portal", feature = "flatpak-portal"\)\)\]\s*compile_error!/);
  assert.match(main, /#\[cfg\(not\(any\(feature = "snap-portal", feature = "flatpak-portal"\)\)\)\]\s*fn token_entry/);
  const initialCheck = main.indexOf("flatpak_portal::initialize()");
  assert.ok(initialCheck > main.indexOf("fn main()"));
  assert.ok(initialCheck < main.indexOf("tauri::Builder::default()", initialCheck));
  assert.ok(flatpak.includes('File::open("/.flatpak-info")'));
  assert.ok(flatpak.includes('std::env::set_var("SECRET_BACKEND", "file")'));
  assert.ok(flatpak.includes('"com.morozhenko.cfvigil.FlatpakCredentials"'));
  assert.ok(snap.includes('"com.morozhenko.cfvigil.SnapCredentials"'));
  assert.match(vault, /vault\.put\(secret\)\?;\s*if vault\.lookup\(\)\?\.as_deref\(\) == Some\(secret\)/);
  assert.match(vault, /vault\.clear\(\)\?;\s*if vault\.lookup\(\)\?\.is_none\(\)/);
  assert.match(flatpak, /portal_vault::verified_store\(&open\(\)\?, secret\)/);
  assert.match(snap, /verified_store\(&open\(\)\?, secret\)/);
  assert.match(checks, /cargo test --locked -p cfvigil --features flatpak-portal flatpak_/);
  for (const path of [".github/workflows/package-candidate.yml", ".github/workflows/windows-candidate.yml", ".github/workflows/snap-candidate.yml", ".github/workflows/protected-release.yml"]) {
    assert.doesNotMatch(read(path), /flatpak-portal/);
  }
});

test("Flatpak portal diagnostics are stable and localized in every supported locale", () => {
  const native = read("apps/desktop/src-tauri/src/native_messages.rs");
  for (const [constant, key] of [["ERROR_FLATPAK_STARTUP_NOT_APPROVED", "settings.autostartPortalNotApproved"], ["ERROR_FLATPAK_STARTUP_UNVERIFIED", "settings.autostartPortalUnverified"]]) {
    const literal = native.match(new RegExp(`pub const ${constant}: &str = ("[^"]+");`));
    assert.ok(literal,constant);
    assert.equal(JSON.parse(literal[1]), catalogs.en[key]);
    for (const locale of ACTIVE_LOCALES) {
      assert.equal(diagnosticText(JSON.parse(literal[1]), locale), catalogs[locale][key]);
      assert.notEqual(catalogs[locale]["settings.autostartPortalAccepted"], catalogs[locale]["settings.autostartDetectedOn"]);
    }
  }
});


test("Flatpak tray uses the existing confined watcher registration without altering native or Snap", () => {
  const tray = read("apps/desktop/src-tauri/src/linux_tray.rs");
  assert.match(tray, /#\[cfg\(feature = "flatpak-portal"\)\]\s*let handler = tray\.disable_dbus_name\(true\)\.spawn\(\)\?/);
  assert.match(tray, /#\[cfg\(not\(feature = "flatpak-portal"\)\)\]\s*let handler = tray\.spawn\(\)\?/);
  assert.match(tray, /app\.manage\(handler\);/);
});
