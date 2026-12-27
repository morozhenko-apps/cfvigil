import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

const root = new URL("../", import.meta.url);
const get = file => readFileSync(new URL(file,root), "utf8");
const main = get("apps/desktop/src-tauri/src/main.rs");
const ui = get("apps/desktop/ui/settings.mjs");
const html = get("apps/desktop/ui/settings.html");
const caps = get("apps/desktop/src-tauri/capabilities/default.json");

test("launch at login is opt-in, native only, and survives missing OS state", () => {
  assert.match(html, /id="autostart" type="checkbox" disabled/);
  assert.match(ui, /autostart: autostartLoaded \? storedAutostart : null/);
  assert.match(ui, /planSettingsApply\(/);
  assert.match(ui, /autostart\.disabled = true/);
  assert.match(main, /fn get_autostart\(app: AppHandle\)/);
  assert.match(main, /fn update_autostart\(app: &AppHandle, requested: Option<bool>\)/);
  assert.match(main, /\.plugin\(tauri_plugin_autostart::Builder::new\(\)\.build\(\)\)/);
  assert.doesNotMatch(caps, /autostart:allow-(enable|disable|is-enabled)/);
});

test("autostart-only saves never trigger Cloudflare refreshes", () => {
  assert.match(main, /if matches!\(action, CredentialAction::None\) \{\s*if needs_refresh\(&previous, &next, false\)/);
  assert.match(main, /None => CredentialAction::None/);
  assert.match(main, /update_autostart\(&app, autostart\)/);
});

test("Flatpak login startup uses explicit portal actions without changing ordinary controls", () => {
  assert.match(html, /id="portal-autostart-row" hidden/);
  assert.match(html, /id="portal-autostart" aria-describedby="autostart-hint" disabled/);
  assert.match(html, /option value="" data-i18n="settings.autostartPortalUnchanged"/);
  assert.match(html, /option value="enable" data-i18n="settings.autostartPortalEnable"/);
  assert.match(html, /option value="disable" data-i18n="settings.autostartPortalDisable"/);
  assert.match(ui, /if \(status === "portal"\) \{\s*portalMode = true;\s*nativeAutostartRow\.hidden = true;\s*portalAutostartRow\.hidden = false;/);
  assert.match(main, /#\[cfg\(not\(feature = "flatpak-portal"\)\)\]\s*#\[tauri::command\]\s*fn get_autostart\(app: AppHandle\) -> Result<bool, String>/);
  assert.match(main, /#\[cfg\(feature = "flatpak-portal"\)\]\s*#\[tauri::command\]\s*fn get_autostart\(\) -> &'static str \{ "portal" \}/);
  assert.match(main, /drop\(_refresh_guard\);\s*if let Some\(enabled\) = autostart \{\s*match flatpak_background::request\(enabled\)\.await/);
  assert.match(ui, /portalMode && submittedAutostart !== null\) \{\s*portalRequestAccepted = true;\s*portalAutostart\.value = ""/);
  assert.match(ui, /portalRequestAccepted = false;\s*portalAutostart\.value = ""/);
  assert.doesNotMatch(caps, /autostart:allow-(enable|disable|is-enabled)/);
});
