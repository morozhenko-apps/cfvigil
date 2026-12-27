#![cfg_attr(all(target_os = "windows", not(debug_assertions)), windows_subsystem = "windows")]

mod cloudflare;
mod card_height;
use card_height::{COMPACT_HEIGHT, EXPANDED_HEIGHT, MIN_EXPANDED_HEIGHT};
mod language;
mod native_messages;
use native_messages as msg;
mod api_budget;
mod analytics;
mod incident_policy;
mod incident_store;
mod polling_policy;
mod security;
mod storage;
mod resource_cache;
#[cfg(all(feature = "snap-portal", not(target_os = "linux")))]
compile_error!("snap-portal is Linux-only");
#[cfg(all(feature = "flatpak-portal", not(target_os = "linux")))]
compile_error!("flatpak-portal is Linux-only");
#[cfg(all(feature = "snap-portal", feature = "flatpak-portal"))]
compile_error!("confined package features are mutually exclusive");
#[cfg(all(any(feature = "snap-portal", feature = "flatpak-portal"), target_os = "linux"))]
mod portal_vault;
#[cfg(all(feature = "snap-portal", target_os = "linux"))]
mod snap_portal;
#[cfg(all(feature = "flatpak-portal", target_os = "linux"))]
mod flatpak_portal;
#[cfg(all(feature = "flatpak-portal", target_os = "linux"))]
mod flatpak_background;
#[cfg(all(feature = "snap-portal", not(feature = "flatpak-portal"), target_os = "linux"))]
use snap_portal as confined_portal;
#[cfg(all(feature = "flatpak-portal", target_os = "linux"))]
use flatpak_portal as confined_portal;
#[cfg(test)]
mod test_http;
#[cfg(target_os = "linux")]
mod linux_surface;
#[cfg(target_os = "linux")]
mod linux_settings;
#[cfg(target_os = "linux")]
mod linux_tray;
#[cfg(target_os = "windows")]
mod windows_card;

use cloudflare::{Cloudflare, DetailCursor, Resource};
use language::LanguagePreference;
use api_budget::ApiBudget;
use incident_store::{IncidentJournal, NotificationWindow};
use polling_policy::poll_delay;
use resource_cache::ResourceCatalogCache;
use serde::{Deserialize, Serialize};
use std::{
    fs,
    collections::{HashMap, HashSet},
    path::PathBuf,
    time::Duration,
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Mutex,
    },
};
use tauri::{AppHandle, Emitter, Manager, State};
#[cfg(not(feature = "flatpak-portal"))]
use tauri_plugin_autostart::ManagerExt as _;
#[cfg(not(target_os = "linux"))]
use tauri::{
    image::Image,
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
};

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
const KEYRING_SERVICE: &str = "com.morozhenko.cfvigil.cloudflare";
#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
const KEYRING_USER: &str = "cloudflare-api-token-v1";
const CARD_WIDTH: f64 = 390.0;

fn default_refresh() -> u64 {
    180
}

#[derive(Clone, Serialize, Deserialize)]
struct Config {
    #[serde(default)]
    account_id: String,
    #[serde(default = "default_refresh")]
    refresh_seconds: u64,
}

impl Default for Config {
    fn default() -> Self {
        Self { account_id: String::new(), refresh_seconds: default_refresh() }
    }
}

#[derive(Clone, Serialize, Deserialize)]
struct HistoryEvent {
    #[serde(default)]
    id: String,
    #[serde(default)]
    category: String,
    at: String,
    key: String,
    name: String,
    message: String,
    #[serde(default)]
    url: String,
}

// Preserve old events.json records, which lacked event IDs and categories.
// IDs remain stable when new items are prepended or the list is filtered.
fn classify_history(message: &str) -> &'static str {
    match message {
        msg::EVENT_BUILD_FAILURE
        | msg::EVENT_RUNTIME_SPIKE
        | msg::EVENT_WAF_SPIKE => "incident",
        msg::EVENT_RUNTIME_RECOVERY
        | msg::EVENT_WAF_RECOVERY => "recovery",
        _ => "update",
    }
}

fn normalize_history(events: &mut [HistoryEvent]) {
    for (index, event) in events.iter_mut().enumerate() {
        if event.id.is_empty() {
            event.id = format!("legacy:{}:{}", index, event.at);
        }
        if event.category.is_empty() {
            event.category = classify_history(&event.message).into();
        }
    }
}

fn new_history_event(current: &Resource, message: &str, index: usize) -> HistoryEvent {
    let at = chrono::Utc::now().to_rfc3339();
    HistoryEvent {
        id: format!("event:{}:{}", at, index),
        category: classify_history(message).into(),
        at,
        key: current.key.clone(),
        name: current.name.clone(),
        message: message.into(),
        url: current.url.clone(),
    }
}

fn history_url<'a>(events: &'a [HistoryEvent], id: &str) -> Result<&'a str, String> {
    let event = events.iter()
        .find(|event| !id.is_empty() && event.id == id)
        .ok_or(msg::ERROR_HISTORY_NOT_FOUND)?;
    if !trusted_dashboard_url(&event.url) {
        return Err(msg::ERROR_HISTORY_DESTINATION.into());
    }
    Ok(&event.url)
}

#[derive(Clone, Serialize)]
struct IncidentNotice {
    key: String,
    message: String,
}

#[derive(Clone, Serialize)]
struct Snapshot {
    ready: bool,
    pending: bool,
    configured: bool,
    resources: Vec<Resource>,
    pending_incident: Option<IncidentNotice>,
    /// Nonsecret Cloudflare endpoint diagnostics, refreshed each poll.
    provider_warnings: Vec<String>,
    storage_warning: bool,
}

struct AppState {
    config: Mutex<Config>,
    language: Mutex<LanguagePreference>,
    resources: Mutex<Vec<Resource>>,
    history: Mutex<Vec<HistoryEvent>>,
    last_notified: Mutex<NotificationWindow>,
    journal: Mutex<IncidentJournal>,
    pending_incident: Mutex<Option<IncidentNotice>>,
    provider_warnings: Mutex<Vec<String>>,
    ready: AtomicBool,
    pending: AtomicBool,
    refresh_lock: tokio::sync::Mutex<()>,
    #[cfg(feature = "flatpak-portal")]
    settings_lock: tokio::sync::Mutex<()>,
    config_revision: AtomicU64,
    poll_refresh: tokio::sync::watch::Sender<u64>,
    storage_warning: bool,
}

fn data_path(app: &AppHandle, filename: &str) -> Result<PathBuf, String> {
    let dir = app.path().app_config_dir().map_err(|_| msg::ERROR_CONFIG_PATH)?;
    fs::create_dir_all(&dir).map_err(|_| msg::ERROR_CONFIG_DIRECTORY)?;
    Ok(dir.join(filename))
}

fn read_json<T: for<'de> Deserialize<'de> + Default>(app: &AppHandle, name: &str) -> Result<storage::Loaded<T>, String> {
    storage::read_or_default(&data_path(app, name)?, storage::MAX_JSON_BYTES)
}

fn write_json<T: Serialize>(app: &AppHandle, name: &str, data: &T) -> Result<(), String> {
    storage::write_atomic(&data_path(app, name)?, data, storage::MAX_JSON_BYTES)
}

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
fn token_entry() -> Result<keyring::Entry, String> {
    keyring::Entry::new(KEYRING_SERVICE, KEYRING_USER)
        .map_err(|_| msg::ERROR_CREDENTIAL_STORE.into())
}

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
fn load_token() -> Result<String, String> {
    token_entry()?
        .get_password()
        .map_err(|_| msg::ERROR_TOKEN_LOCKED.into())
}

#[cfg(any(feature = "snap-portal", feature = "flatpak-portal"))]
fn load_token() -> Result<String, String> {
    confined_portal::read()?.ok_or_else(|| msg::ERROR_TOKEN_LOCKED.into())
}

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
fn token_status() -> Result<bool, String> {
    let entry = token_entry()?;
    match entry.get_password() {
        Ok(value) => Ok(!value.is_empty()),
        Err(keyring::Error::NoEntry) => Ok(false),
        Err(_) => Err(msg::ERROR_TOKEN_LOCKED.to_owned()),
    }
}

#[cfg(any(feature = "snap-portal", feature = "flatpak-portal"))]
fn token_status() -> Result<bool, String> {
    confined_portal::read().map(|value| value.is_some_and(|token| !token.is_empty()))
}

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
fn store_token(secret: &str) -> Result<(), String> {
    token_entry()?.set_password(secret).map_err(|_| msg::ERROR_TOKEN_WRITE.into())
}

#[cfg(any(feature = "snap-portal", feature = "flatpak-portal"))]
fn store_token(secret: &str) -> Result<(), String> {
    confined_portal::store(secret)
}

/// Check keyring presence without exposing a token string to the WebView.
/// Keep a locked or inaccessible vault distinct from an empty vault.
#[tauri::command]
async fn get_token_status(state: State<'_, AppState>) -> Result<bool, String> {
    let _credential_guard = state.refresh_lock.lock().await;
    if state.config.lock().unwrap().account_id.is_empty() {
        return Ok(false);
    }
    tauri::async_runtime::spawn_blocking(token_status).await.map_err(|_| msg::ERROR_CREDENTIAL_SERVICE) ?
}


#[tauri::command]
fn get_language(state: State<'_, AppState>) -> String {
    state.language.lock().unwrap().locale.clone()
}

// Locale preferences must never reset provider readiness, notification IDs
// or the one and only polling loop. They are stored separately from credentials.
fn commit_language(app: &AppHandle, state: &AppState, language: String) -> Result<(), String> {
    if !language::supported(&language) {
        return Err("Unsupported interface language".into());
    }
    let mut current = state.language.lock().unwrap();
    if current.locale == language { return Ok(()) }
    let next = LanguagePreference { locale: language.clone() };
    write_json(app, "language.json", &next)?;
    *current = next;
    drop(current);
    update_native_language(app, &language);
    let _ = app.emit("cfvigil-language-changed", language);
    Ok(())
}

#[tauri::command]
fn set_language(app: AppHandle, state: State<'_, AppState>, language: String) -> Result<(), String> {
    commit_language(&app, &state, language)
}

fn update_native_language(app: &AppHandle, locale: &str) {
    #[cfg(target_os = "linux")]
    linux_tray::set_language(app, locale);
    for label in ["settings", "history", "about"] {
        if let Some(window) = app.get_webview_window(label) {
            let _ = window.set_title(language::window_title(locale, label));
        }
    }
    #[cfg(not(target_os = "linux"))]
    if let Some(tray) = app.tray_by_id("cfvigil") {
        // Preserve the tray event handler; only replace its localized menu.
        if let Ok(menu) = translated_tray_menu(app, locale) {
            let _ = tray.set_menu(Some(menu));
        }
    }
}

#[cfg(not(target_os = "linux"))]
fn translated_tray_menu(app: &AppHandle, locale: &str) -> tauri::Result<Menu<tauri::Wry>> {
    let open = MenuItem::with_id(app, "open", language::menu(locale, "open"), true, None::<&str>)?;
    let history = MenuItem::with_id(app, "history", language::menu(locale, "history"), true, None::<&str>)?;
    let settings = MenuItem::with_id(app, "settings", language::menu(locale, "settings"), true, None::<&str>)?;
    let about = MenuItem::with_id(app, "about", language::menu(locale, "about"), true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", language::menu(locale, "quit"), true, None::<&str>)?;
    Menu::with_items(app, &[&open, &history, &settings, &about, &quit])
}

#[tauri::command]
fn get_settings(state: State<'_, AppState>) -> Config {
    state.config.lock().unwrap().clone()
}

fn current_snapshot(state: &AppState) -> Snapshot {
    Snapshot {
        ready: state.ready.load(Ordering::Acquire),
        pending: state.pending.load(Ordering::Acquire),
        configured: !state.config.lock().unwrap().account_id.is_empty(),
        resources: state.resources.lock().unwrap().clone(),
        pending_incident: state.pending_incident.lock().unwrap().clone(),
        provider_warnings: state.provider_warnings.lock().unwrap().clone(),
        storage_warning: state.storage_warning,
    }
}

fn publish_snapshot(app: &AppHandle, state: &AppState) {
    let _ = app.emit("cfvigil-resources", current_snapshot(state));
}

fn invalidate_resources(state: &AppState, reason: &str) {
    state.ready.store(false, Ordering::Release);
    for resource in state.resources.lock().unwrap().iter_mut() {
        resource.status = "unknown".into();
        resource.detail = reason.to_owned();
    }
}

fn report_sync_failure(app: &AppHandle, state: &AppState, message: &str) {
    state.pending.store(false, Ordering::Release);
    invalidate_resources(state, msg::DATA_STALE);
    *state.provider_warnings.lock().unwrap() = vec![message.to_owned()];
    publish_snapshot(app, state);
    let _ = app.emit("cfvigil-sync-error", message);
}

fn needs_refresh(old: &Config, next: &Config, token_replaced: bool) -> bool {
    token_replaced
        || old.account_id != next.account_id
        || old.refresh_seconds != next.refresh_seconds
}

fn superseded_revision(revision: &AtomicU64, captured: u64) -> bool {
    revision.load(Ordering::Acquire) != captured
}

#[derive(PartialEq, Eq)]
enum CredentialAction {
    None,
    Disconnect,
    RequireNewToken,
    Replace(String),
}

fn credential_action(previous: &Config, account_id: &str, token: Option<String>)
    -> CredentialAction {
    match token {
        Some(value) => CredentialAction::Replace(value),
        None if account_id.is_empty() && !previous.account_id.is_empty() => CredentialAction::Disconnect,
        None if !account_id.is_empty() && previous.account_id != account_id => CredentialAction::RequireNewToken,
        None => CredentialAction::None,
    }
}

// One durable disconnection barrier precedes every credential replacement.
// A failure to save the barrier cannot be mistaken for a successful logout;
// after it succeeds there is no path that restores the previous connection.
fn commit_credential_transition(
    action: CredentialAction,
    previous: &Config,
    next: &Config,
    mut persist: impl FnMut(&Config) -> Result<(), String>,
    mut publish: impl FnMut(&Config),
    mut erase: impl FnMut() -> Result<(), String>,
    prepare: impl FnOnce(&Config) -> Result<(), String>,
    write: impl FnOnce(&str) -> Result<(), String>,
) -> Result<(), String> {
    if matches!(action, CredentialAction::None) { return Ok(()); }
    let disconnected = Config {
        account_id: String::new(),
        refresh_seconds: if next.account_id.is_empty() { next.refresh_seconds } else { previous.refresh_seconds },
    };
    if let Err(error) = persist(&disconnected) {
        // Storage failure cannot leave a previous session usable in this
        // process. Without a persisted barrier, try to erase the credential
        // and report the failure; never install a new token.
        publish(&disconnected);
        let _ = erase();
        return Err(error);
    }
    publish(&disconnected);
    erase()?;
    match action {
        CredentialAction::Disconnect => Ok(()),
        CredentialAction::RequireNewToken => Err(msg::ERROR_NEW_TOKEN_REQUIRED.into()),
        CredentialAction::Replace(secret) => {
            prepare(next)?;
            if let Err(error) = write(&secret) {
                // A failed native write may have partially stored the replacement.
                // Keep the durable disconnected state regardless of cleanup outcome.
                let _ = erase();
                return Err(error);
            }
            if let Err(error) = persist(next) {
                let _ = erase();
                return Err(error);
            }
            publish(next);
            Ok(())
        }
        CredentialAction::None => unreachable!(),
    }
}

#[cfg(not(any(feature = "snap-portal", feature = "flatpak-portal")))]
fn erase_token() -> Result<(), String> {
    match token_entry()?.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(_) => Err(msg::ERROR_TOKEN_DELETE.into()),
    }
}

#[cfg(any(feature = "snap-portal", feature = "flatpak-portal"))]
fn erase_token() -> Result<(), String> {
    confined_portal::erase()
}

fn account_history_filename(account_id: &str) -> Option<String> {
    if account_id.len() == 32 && account_id.bytes().all(|ch| ch.is_ascii_hexdigit()) {
        Some(format!("events.{}.json", account_id.to_ascii_lowercase()))
    } else {
        None
    }
}

fn load_account_history(app: &AppHandle, account_id: &str, migrate_legacy: bool) -> Result<storage::Loaded<Vec<HistoryEvent>>, String> {
    let Some(filename) = account_history_filename(account_id) else {
        return Ok(storage::Loaded { value: Vec::new(), quarantined: false });
    };
    let scoped = data_path(app, &filename)?;
    if migrate_legacy && matches!(fs::symlink_metadata(&scoped), Err(ref error) if error.kind() == std::io::ErrorKind::NotFound) {
        let legacy = data_path(app, "events.json")?;
        let loaded = storage::read_or_default::<Vec<HistoryEvent>>(&legacy, storage::MAX_JSON_BYTES)?;
        if loaded.quarantined { return Ok(loaded); }
        if legacy.is_file() {
            // The initially configured account owns the legacy record. Move rather
            // than copy it; subsequent logins never import unscoped history.
            fs::rename(&legacy, &scoped).map_err(|_| msg::STORAGE_PERSIST)?;
        }
    }
    storage::read_or_default(&scoped, storage::MAX_JSON_BYTES)
}

fn publish_connection(app: &AppHandle, state: &AppState, config: &Config, history: Vec<HistoryEvent>) {
    state.config_revision.fetch_add(1, Ordering::AcqRel);
    state.ready.store(false, Ordering::Release);
    state.pending.store(!config.account_id.is_empty(), Ordering::Release);
    state.provider_warnings.lock().unwrap().clear();
    state.resources.lock().unwrap().clear();
    state.last_notified.lock().unwrap().clear();
    *state.journal.lock().unwrap() = IncidentJournal::empty(&config.account_id);
    *state.pending_incident.lock().unwrap() = None;
    *state.history.lock().unwrap() = history;
    *state.config.lock().unwrap() = config.clone();
    publish_snapshot(app, state);
    let _ = app.emit("cfvigil-history-changed", ());
    state.poll_refresh.send_modify(|revision| *revision = revision.wrapping_add(1));
}

// No start-at-login entry is installed unless the user explicitly opts in.
// Read the real platform registration, not a potentially stale JSON flag.
#[cfg(not(feature = "flatpak-portal"))]
#[tauri::command]
fn get_autostart(app: AppHandle) -> Result<bool, String> {
    app.autolaunch().is_enabled()
        .map_err(|_| msg::ERROR_AUTOSTART_CHECK.into())
}

// The Background portal has no current-registration getter. The serialized
// bool remains unchanged for native and Snap clients; only the Flatpak build
// advertises explicit request mode.
#[cfg(feature = "flatpak-portal")]
#[tauri::command]
fn get_autostart() -> &'static str { "portal" }

// This controls *both* real OS autostart behavior and deterministic
// failure injection. An unchanged state must never invoke native APIs.
#[cfg(any(not(feature = "flatpak-portal"), test))]
fn apply_autostart(
    requested: Option<bool>,
    read: impl FnOnce() -> Result<bool, String>,
    change: impl FnOnce(bool) -> Result<(), String>,
) -> Result<(), String> {
    let Some(enabled) = requested else { return Ok(()) };
    let current = read()?;
    if current == enabled { return Ok(()) }
    change(enabled)
}

#[cfg(not(feature = "flatpak-portal"))]
fn update_autostart(app: &AppHandle, requested: Option<bool>) -> Result<(), String> {
    apply_autostart(
        requested,
        || app.autolaunch().is_enabled().map_err(|_| msg::ERROR_AUTOSTART_READ.into()),
        |enabled| {
            let manager = app.autolaunch();
            let result = if enabled { manager.enable() } else { manager.disable() };
            result.map_err(|_| msg::ERROR_AUTOSTART_UPDATE.into())
        },
    )
}

#[tauri::command]
fn get_snapshot(state: State<'_, AppState>) -> Snapshot {
    current_snapshot(&state)
}

#[tauri::command]
fn acknowledge_incident(state: State<'_, AppState>) {
    *state.pending_incident.lock().unwrap() = None;
}

#[tauri::command]
fn get_history(state: State<'_, AppState>) -> Vec<HistoryEvent> {
    if state.config.lock().unwrap().account_id.is_empty() { return Vec::new(); }
    state.history.lock().unwrap().clone()
}

#[tauri::command]
fn get_app_version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[tauri::command]
fn open_about_website() -> Result<(), String> {
    open::that("https://morozhenko.com/").map_err(|_| msg::ERROR_BROWSER.into())
}

#[tauri::command]
fn open_about_source() -> Result<(), String> {
    open::that("https://github.com/morozhenko-apps/cfvigil")
        .map_err(|_| msg::ERROR_BROWSER.into())
}


#[tauri::command]
async fn save_settings(
    app: AppHandle,
    state: State<'_, AppState>,
    account_id: String,
    token: Option<String>,
    refresh_seconds: u64,
    autostart: Option<bool>,
    language: String,
) -> Result<(), String> {
    if !language::supported(&language) { return Err("Unsupported interface language".into()); }
    // No Cloudflare account is necessary to save locale, interval or autostart.
    // Credentials become mandatory only when an account is actually configured.
    if (!account_id.is_empty() && (account_id.len() != 32 ||
        !account_id.bytes().all(|ch| ch.is_ascii_hexdigit())))
        || (account_id.is_empty() && token.is_some()) {
        return Err(msg::ERROR_ACCOUNT_ID.into());
    }
    if ![60, 180, 300, 600].contains(&refresh_seconds) {
        return Err(msg::ERROR_INTERVAL.into());
    }
    if token.as_ref().is_some_and(|value| {
        value.len() < 20 || value.len() > 4096 || value.chars().any(char::is_whitespace)
    }) {
        return Err(msg::ERROR_TOKEN_FORMAT.into());
    }
    // Serialize credentials, settings and network reads: no request may use
    // an old account ID with a newly replaced OS-keyring token.
    #[cfg(feature = "flatpak-portal")]
    let _settings_guard = state.settings_lock.lock().await;
    let _refresh_guard = state.refresh_lock.lock().await;
    let previous = state.config.lock().unwrap().clone();
    let action = credential_action(&previous, &account_id, token);
    let next = Config { account_id: account_id.to_ascii_lowercase(), refresh_seconds };
    if matches!(action, CredentialAction::None) {
        if needs_refresh(&previous, &next, false) {
            write_json(&app, "settings.json", &next)?;
            *state.config.lock().unwrap() = next.clone();
            state.config_revision.fetch_add(1, Ordering::AcqRel);
            state.pending.store(!next.account_id.is_empty(), Ordering::Release);
            state.provider_warnings.lock().unwrap().clear();
            invalidate_resources(&state, msg::DATA_PENDING);
            *state.pending_incident.lock().unwrap() = None;
            publish_snapshot(&app, &state);
            state.poll_refresh.send_modify(|revision| *revision = revision.wrapping_add(1));
        }
    } else {
        // Keep all native credential-store calls off the async runtime. The
        // credential lock remains held until the two-stage operation finishes.
        let handle = app.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let state = handle.state::<AppState>();
            let prepared_history = std::cell::RefCell::new(Vec::new());
            commit_credential_transition(action, &previous, &next,
                |config| write_json(&handle, "settings.json", config),
                |config| {
                    let events = if config.account_id.is_empty() { Vec::new() }
                        else { std::mem::take(&mut *prepared_history.borrow_mut()) };
                    publish_connection(&handle, &state, config, events);
                },
                erase_token,
                |config| {
                    let mut history = load_account_history(&handle, &config.account_id, false)?.value;
                    history.truncate(500);
                    normalize_history(&mut history);
                    let filename = account_history_filename(&config.account_id).ok_or(msg::ERROR_ACCOUNT_ID)?;
                    // Establish account ownership before committing the new configuration.
                    write_json(&handle, &filename, &history)?;
                    *prepared_history.borrow_mut() = history;
                    write_json(&handle, "resource-catalog.json", &ResourceCatalogCache {
                        account_id: config.account_id.clone(), resources: Vec::new(),
                    })?;
                    write_json(&handle, "incident-state.json", &IncidentJournal::empty(&config.account_id))
                },
                store_token,
            )
        }).await.map_err(|_| msg::ERROR_CREDENTIAL_SERVICE)??;
    }
    // Settings may have saved even when the OS prevents autostart updates.
    // Report the partial outcome instead of silently claiming success.
    #[cfg(not(feature = "flatpak-portal"))]
    update_autostart(&app, autostart)
        .map_err(|message| format!("Connection settings saved; {message}"))?;
    #[cfg(feature = "flatpak-portal")]
    {
        // Account writes remain serialized, but a user-facing permission
        // prompt must not hold the Cloudflare network/credential guard.
        drop(_refresh_guard);
        if let Some(enabled) = autostart {
            match flatpak_background::request(enabled).await {
                flatpak_background::StartupOutcome::Granted => (),
                flatpak_background::StartupOutcome::NotApproved =>
                    return Err(msg::ERROR_FLATPAK_STARTUP_NOT_APPROVED.into()),
                flatpak_background::StartupOutcome::Unknown =>
                    return Err(msg::ERROR_FLATPAK_STARTUP_UNVERIFIED.into()),
            }
        }
    }
    // Language is committed only after the primary settings have passed
    // validation and persistence. Never apply drafts on select.change.
    commit_language(&app, &state, language)?;
    Ok(())
}

fn show_window(app: &AppHandle, label: &str) {
    if let Some(window) = app.get_webview_window(label) {
        if let Some(icon) = app.default_window_icon().cloned() {
            let _ = window.set_icon(icon);
        }
        #[cfg(target_os = "linux")]
        if let Ok(native) = window.gtk_window() {
            use gtk::prelude::*;
            native.set_icon_name(Some("cfvigil"));
        }
        let _ = window.show();
        let _ = window.set_focus();
        if label == "settings" {
            let _ = app.emit_to("settings", "cfvigil-settings-opened", ());
        }
    }
}

fn show_card(app: &AppHandle) {
    #[cfg(target_os = "windows")]
    if let Some(window) = app.get_webview_window("main") {
        // Already open: do not reset WebView state while leaving its large
        // expanded native rectangle on screen (blank drawer and huge gap).
        if window.is_visible().unwrap_or(false) {
            let _ = window.set_focus();
            return;
        }
        windows_card::restore_for_show(app, &window);
        let _ = app.emit("cfvigil-card-reset", ());
        let _ = window.show();
        let _ = window.set_focus();
        let _ = app.emit("cfvigil-card-shown", ());
        return;
    }
    #[cfg(target_os = "linux")]
    if linux_surface::enabled() {
        let _ = linux_surface::request_resize(app, COMPACT_HEIGHT as i32);
        let _ = app.emit("cfvigil-card-reset", ());
        let _ = linux_surface::show(app);
        let _ = app.emit("cfvigil-card-shown", ());
        return;
    }
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.set_focus();
        let _ = app.emit("cfvigil-card-reset", ());
        let _ = app.emit("cfvigil-card-shown", ());
    }
}

#[tauri::command]
fn hide_card(app: AppHandle) {
    *app.state::<AppState>().pending_incident.lock().unwrap() = None;
    #[cfg(target_os = "windows")]
    if let Some(window) = app.get_webview_window("main") {
        // A hidden window must always be compact when next shown; preserve
        // bottom anchor instead of cumulatively shifting Y on each resize.
        let _ = window.hide();
        windows_card::collapse_hidden(&app, &window);
        let _ = app.emit("cfvigil-card-hidden", ());
        return;
    }
    #[cfg(target_os = "linux")]
    if linux_surface::enabled() {
        let _ = linux_surface::hide(&app);
        let _ = linux_surface::request_resize(&app, COMPACT_HEIGHT as i32);
        let _ = app.emit("cfvigil-card-hidden", ());
        return;
    }
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.hide();
    }
    let _ = app.emit("cfvigil-card-hidden", ());
}

#[tauri::command]
async fn start_card_drag(app: AppHandle) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    windows_card::begin_drag(&app);
    #[cfg(target_os = "linux")]
    if linux_surface::enabled() { return linux_surface::start_drag(&app).await; }
    let window = app.get_webview_window("main").ok_or(msg::ERROR_CARD_MISSING)?;
    let result = window.start_dragging().map_err(|_| "Unable to drag card".to_owned());
    #[cfg(target_os = "windows")]
    if result.is_err() { windows_card::end_drag(&app); }
    result
}

#[tauri::command]
async fn stop_card_drag(app: AppHandle) -> Result<(), String> {
    #[cfg(target_os = "windows")]
    windows_card::end_drag(&app);
    #[cfg(target_os = "linux")]
    if linux_surface::enabled() { return linux_surface::stop_drag(&app).await; }
    let _ = app;
    Ok(())
}

/// Browser content sizes its localized form; only native owns OS window size.
#[tauri::command]
fn start_settings_drag(app: AppHandle) -> Result<(), String> {
    app.get_webview_window("settings")
        .ok_or("Settings window unavailable")?
        .start_dragging()
        .map_err(|err| format!("Unable to move Settings window: {err}"))
}

#[tauri::command]
fn start_about_drag(app: AppHandle) -> Result<(), String> {
    app.get_webview_window("about")
        .ok_or("About window unavailable")?
        .start_dragging()
        .map_err(|_| "Unable to move About window".to_owned())
}

#[tauri::command]
fn fit_settings(app: AppHandle, height: f64) -> Result<(), String> {
    if !height.is_finite() { return Err("Invalid settings height".into()); }
    #[cfg(target_os = "linux")]
    if linux_settings::enabled() {
        return linux_settings::fit(&app, height.ceil() as i32);
    }
    let window = app.get_webview_window("settings").ok_or("Settings window unavailable")?;
    let height = height.clamp(370.0, 740.0);
    let scale = window.scale_factor().unwrap_or(1.0);
    let target_width = (460.0 * scale).round() as i64;
    let target_height = (height * scale).round() as i64;
    if let Ok(actual) = window.inner_size() {
        // Skip an identical OS resize. A no-op must not alter placement on KDE.
        if (i64::from(actual.width) - target_width).abs() <= 1 &&
            (i64::from(actual.height) - target_height).abs() <= 1 {
            return Ok(());
        }
        if std::env::var_os("CFVIGIL_UI_DEBUG").is_some() {
            eprintln!(
                "CFVigil Settings fit: current={}x{} target={}x{} scale={scale}",
                actual.width, actual.height, target_width, target_height
            );
        }
    }
    window.set_size(tauri::LogicalSize::new(460.0, height))
        .map_err(|_| "Unable to size settings window".into())
}

#[tauri::command]
async fn set_card_expanded(app: AppHandle, expanded: bool, height: Option<f64>) -> Result<(), String> {
    let window = app.get_webview_window("main").ok_or(msg::ERROR_CARD_MISSING)?;
    // The DOM measures the content, but native code owns both the limits
    // and the bottom-anchored resize. Never accept NaN or unbounded height.
    let height = if expanded {
        let requested = height.unwrap_or(EXPANDED_HEIGHT);
        if !requested.is_finite() { return Err(msg::ERROR_RESIZE.into()); }
        requested.clamp(MIN_EXPANDED_HEIGHT, EXPANDED_HEIGHT)
    } else { COMPACT_HEIGHT };
    #[cfg(target_os = "linux")]
    if linux_surface::enabled() {
        return linux_surface::resize(app, height as i32).await;
    }
    #[cfg(target_os = "windows")]
    {
        return windows_card::resize_anchored(&app, &window, height);
    }
    #[cfg(not(target_os = "windows"))]
    {
        let old_position = window.outer_position().ok();
        let old_size = window.outer_size().ok();
        window.set_size(tauri::LogicalSize::new(CARD_WIDTH, height))
            .map_err(|_| msg::ERROR_RESIZE)?;
        if let (Some(position), Some(size)) = (old_position, old_size) {
            let scale = window.scale_factor().unwrap_or(1.0);
            let bottom = i64::from(position.y) + i64::from(size.height);
            let next_top = bottom - (height * scale).round() as i64;
            if let Ok(top) = i32::try_from(next_top) {
                let _ = window.set_position(tauri::PhysicalPosition::new(position.x, top));
            }
        }
        Ok(())
    }
}

fn trusted_dashboard_url(candidate: &str) -> bool {
    let Ok(parsed) = reqwest::Url::parse(candidate) else { return false };
    // URL parsers canonicalize :443 away, so insist on the literal
    // native Dashboard authority as well as validating the parsed origin.
    candidate.starts_with("https://dash.cloudflare.com/")
        && parsed.scheme() == "https"
        && parsed.host_str() == Some("dash.cloudflare.com")
        && parsed.port().is_none()
        && parsed.username().is_empty()
        && parsed.password().is_none()
}

fn open_key(state: &AppState, key: &str) -> Result<(), String> {
    let url = state.resources.lock().unwrap().iter()
        .find(|resource| resource.key == key)
        .map(|resource| resource.url.clone())
        .ok_or(msg::ERROR_RESOURCE_MISSING)?;
    if !trusted_dashboard_url(&url) {
        return Err(msg::ERROR_EXTERNAL_DESTINATION.into());
    }
    open::that(&url).map_err(|_| msg::ERROR_BROWSER.into())
}

#[tauri::command]
fn open_resource(state: State<'_, AppState>, key: String) -> Result<(), String> {
    open_key(&state, &key)
}

#[tauri::command]
fn open_history_event(state: State<'_, AppState>, id: String) -> Result<(), String> {
    if state.config.lock().unwrap().account_id.is_empty() { return Err(msg::ERROR_HISTORY_NOT_FOUND.into()); }
    // The URL belongs to the selected historical event, not the current
    // resource (which may now point at a different deployment).
    let url = {
        let history = state.history.lock().unwrap();
        history_url(&history, &id)?.to_owned()
    };
    open::that(url).map_err(|_| msg::ERROR_BROWSER.into())
}

// A temporarily unavailable catalog cannot prove resource removal.
fn preserve_unverified_catalogs(
    current: &mut Vec<Resource>,
    previous: &[Resource],
    workers_complete: bool,
    pages_complete: bool,
) {
    for old in previous {
        let missing_catalog = (old.kind == "worker" && !workers_complete)
            || (old.kind == "pages" && !pages_complete);
        if missing_catalog && !current.iter().any(|item| item.key == old.key) {
            let mut stale = old.clone();
            stale.status = "unknown".into();
            stale.detail = msg::DATA_CATALOG_UNAVAILABLE.into();
            current.push(stale);
        }
    }
}

// Only a successfully queried zone may resolve a previous WAF incident.
fn preserved_waf(previous: &[Resource], verified: &HashSet<String>) -> Vec<Resource> {
    previous.iter().filter(|old| old.kind == "zone" && !verified.contains(&old.key))
        .map(|old| {
            let mut stale = old.clone();
            stale.status = "unknown".into();
            stale.detail = msg::DATA_WAF_UNAVAILABLE.into();
            stale
        }).collect()
}

#[derive(Default)]
struct PollProgress {
    revision: Option<u64>,
    cursor: DetailCursor,
    prior_deferred: HashSet<String>,
    // Last observed deployment before a planned deferral. Kept only in memory
    // and only for catalog rows, so grey slices do not fabricate new events.
    deferred_prior: HashMap<String, Resource>,
    // Verified deployment observations are independent of the runtime overlay.
    worker_deployments: HashMap<String, Resource>,
}

impl PollProgress {
    fn begin_revision(&mut self, revision: u64) {
        if self.revision != Some(revision) {
            *self = Self { revision: Some(revision), ..Self::default() };
        }
    }

    fn transition_baseline(&mut self, previous: Option<&Resource>, current: &Resource,
        deferred: bool,
    ) -> Option<Resource> {
        fn verified_deployment(row: &Resource) -> bool {
            (row.kind == "worker" || row.kind == "pages")
                && row.status != "unknown" && row.attempt_id != "runtime-error-spike"
        }
        if deferred {
            if let Some(old) = previous.filter(|row| verified_deployment(row)) {
                self.deferred_prior.insert(current.key.clone(), old.clone());
            }
        }
        let baseline = if previous.is_some_and(|row| row.status == "unknown"
            && row.attempt_id != "runtime-error-spike")
        {
            self.deferred_prior.get(&current.key).or(previous).cloned()
        } else {
            previous.cloned()
        };
        if !deferred && verified_deployment(current) {
            self.deferred_prior.remove(&current.key);
        }
        baseline
    }
    fn transition_events<'a>(&mut self, previous_row: Option<&Resource>,
        current: &'a Resource, raw_worker: Option<&'a Resource>, deferred: bool,
        verified_runtime_clear: bool,
    ) -> Vec<(&'a Resource, &'static str)> {
        let old = self.transition_baseline(previous_row, current, deferred);
        // Only zone-level WAF incidents alert on first observation. Pre-existing
        // Workers/Pages deployment attempts do not spam at initial launch.
        let message = match old.as_ref() {
            // A stale startup roster (or first scheduled deployment detail)
            // must not fabricate a new deployment event. Runtime evidence
            // is independent: a new spike after a deferred poll still alerts.
            Some(old) if old.detail == msg::DATA_STALE && old.attempt_id.is_empty()
                && !(self.prior_deferred.contains(&current.key)
                    && current.attempt_id == "runtime-error-spike") => None,
            Some(old) => incident_policy::describe_transition(
                old, current, verified_runtime_clear,
            ),
            None => incident_policy::initial_security_event(current),
        };
        let mut events: Vec<_> = message.into_iter().map(|message| (current, message)).collect();
        if let Some(raw) = raw_worker.filter(|row| row.kind == "worker"
            && matches!(row.status.as_str(), "healthy" | "deploying" | "failed")
            && !row.attempt_id.is_empty() && row.attempt_id != "runtime-error-spike")
        {
            let previous_deployment = self.worker_deployments.insert(raw.key.clone(), raw.clone());
            let runtime_overlaid = current.attempt_id == "runtime-error-spike"
                || previous_row.is_some_and(|row| row.attempt_id == "runtime-error-spike");
            if runtime_overlaid {
                // The runtime row is never evidence of a deployment's previous
                // status. Compare raw verified observations, silently seeding
                // first observation as on ordinary startup.
                if let Some(before) = previous_deployment.as_ref() {
                    if let Some(deployment_event) = incident_policy::describe_transition(before, raw, false) {
                        events.push((raw, deployment_event));
                    }
                }
            }
        }
        events
    }
}

async fn refresh_once(app: AppHandle, budget: &ApiBudget, progress: &mut PollProgress) -> bool {
    let state = app.state::<AppState>();
    // Hold the credential lock ONLY to take a consistent account/token
    // snapshot. Cloudflare discovery + metrics may take many seconds and must
    // never block a settings Apply. A revision check before publication
    // discards data fetched using outdated credentials.
    let (config, token, revision) = {
        let _credential_guard = state.refresh_lock.lock().await;
        let config = state.config.lock().unwrap().clone();
        if config.account_id.is_empty() {
            state.pending.store(false, Ordering::Release);
            return true;
        }
        let token = match tauri::async_runtime::spawn_blocking(load_token).await {
            Ok(Ok(token)) => token,
            _ => {
                report_sync_failure(&app, &state, msg::DATA_CREDENTIALS_UNAVAILABLE);
                return false;
            }
        };
        (config, token, state.config_revision.load(Ordering::Acquire))
    };
    progress.begin_revision(revision);
    let result = match Cloudflare::new() {
        Ok(api) => api.discover_rotating(&config.account_id, &token, budget, &mut progress.cursor).await,
        Err(message) => Err(message),
    };
    let discovery = match result {
        Ok(discovery) => discovery,
        Err(message) => {
            let _guard = state.refresh_lock.lock().await;
            if superseded_revision(&state.config_revision, revision) {
                return true; // The new settings already scheduled a fresh poll.
            }
            report_sync_failure(&app, &state, &message);
            return false;
        }
    };
    let core_complete = discovery.complete;
    // A permanently denied Pages scope must not back off verified Workers
    // polling to 30 minutes. Backoff is reserved for total discovery outage
    // and API-budget exhaustion; partial provider failures remain visible.
    let catalog_available = discovery.workers_complete || discovery.pages_complete;
    let warnings = discovery.warnings;
    let deferred = discovery.deferred;
    let previous = state.resources.lock().unwrap().clone();
    let worker_names: HashSet<String> = discovery.resources.iter()
        .filter(|resource| resource.kind == "worker")
        .map(|resource| resource.name.clone()).collect();
    let mut resources = discovery.resources;
    // Capture verified provider rows before analytics can replace their
    // display state with an independent runtime incident.
    let raw_workers: HashMap<String, Resource> = resources.iter()
        .filter(|row| row.kind == "worker")
        .map(|row| (row.key.clone(), row.clone())).collect();
    preserve_unverified_catalogs(&mut resources, &previous,
        discovery.workers_complete, discovery.pages_complete);
    // Metrics never probe the deployed application. Unavailable analytics
    // leave deployment status unchanged rather than inventing an incident.
    let verified_runtime_clear = match analytics::query_spikes(&config.account_id, &token, &worker_names, budget).await {
        Ok(scan) => {
            for resource in resources.iter_mut().filter(|resource| resource.kind == "worker") {
                if let Some(spike) = scan.spikes.get(&resource.name) {
                    let old_alert = previous.iter().find(|old| old.key == resource.key)
                        .filter(|old| old.attempt_id == "runtime-error-spike");
                    resource.changed_at = old_alert
                        .map(|old| old.changed_at.clone())
                        .unwrap_or_else(|| chrono::Utc::now().to_rfc3339());
                    resource.status = "failed".into();
                    resource.detail = msg::worker_spike_detail(spike.errors, spike.requests, spike.ratio);
                    resource.attempt_id = "runtime-error-spike".into();
                } else if scan.unverified.contains(&resource.name) {
                    if let Some(old) = previous.iter().find(|old| old.key == resource.key)
                        .filter(|old| old.attempt_id == "runtime-error-spike")
                    {
                        resource.status = "unknown".into();
                        resource.detail = msg::DATA_WORKERS_ANALYTICS_UNAVAILABLE.into();
                        resource.changed_at = old.changed_at.clone();
                        resource.attempt_id = old.attempt_id.clone();
                    }
                }
            }
            scan.verified_clear
        }
        Err(_) => {
            // Total analytics failure also cannot confirm a recovery.
            for resource in resources.iter_mut().filter(|resource| resource.kind == "worker") {
                if let Some(old) = previous.iter().find(|old| old.key == resource.key)
                    .filter(|old| old.attempt_id == "runtime-error-spike")
                {
                    resource.status = "unknown".into();
                    resource.detail = msg::DATA_WORKERS_ANALYTICS_UNAVAILABLE.into();
                    resource.changed_at = old.changed_at.clone();
                    resource.attempt_id = old.attempt_id.clone();
                }
            }
            HashSet::new()
        }
    };
    let verified_zones = match security::detect(&config.account_id, &token, budget).await {
        Ok(mut report) => {
            for current in &mut report.incidents {
                if let Some(old) = previous.iter().find(|old| {
                    old.key == current.key && old.attempt_id == "waf-block-spike"
                }) {
                    current.changed_at = old.changed_at.clone();
                }
            }
            resources.extend(report.incidents);
            // Do not grey out or resolve the zones that did answer; only
            // unverified previous incidents remain grey.
            resources.extend(preserved_waf(&previous, &report.verified_zones));
            report.verified_zones
        }
        Err(_) => {
            resources.extend(preserved_waf(&previous, &HashSet::new()));
            HashSet::new()
        }
    };
    resources.sort_by(|a,b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
    let _credential_guard = state.refresh_lock.lock().await;
    if superseded_revision(&state.config_revision, revision) {
        // A concurrent Apply won: never publish old-account rows, incidents,
        // notifications or journal snapshots.
        return true;
    }
    if catalog_available {
        if let Some(catalog) = ResourceCatalogCache::from_discovery(&config.account_id, &resources) {
            if let Err(error) = write_json(&app, "resource-catalog.json", &catalog) {
                eprintln!("CFVigil: could not persist resource catalog: {error}");
            }
        }
    }
    *state.provider_warnings.lock().unwrap() = warnings;
    state.ready.store(core_complete, Ordering::Release);
    state.pending.store(false, Ordering::Release);
    *state.resources.lock().unwrap() = resources.clone();
    publish_snapshot(&app, &state);
    if !core_complete {
        let _ = app.emit("cfvigil-sync-error", msg::DATA_PARTIAL);
    }
    let mut events = Vec::new();
    for current in &resources {
        let previous_row = previous.iter().find(|entry| entry.key == current.key);
        for (current, message) in progress.transition_events(
            previous_row, current, raw_workers.get(&current.key), deferred.contains(&current.key),
            current.kind == "worker" && verified_runtime_clear.contains(&current.name),
        ) {
            if message == msg::EVENT_RUNTIME_RECOVERY {
                state.last_notified.lock().unwrap().remove(
                    &format!("{}:runtime-spike", current.key)
                );
            }
            let notification = incident_policy::notification_identity(current, message);
            if let Some(identity) = notification.as_ref() {
                // Reconnects and transient API errors must not re-alert an
                // already acknowledged attempt as if it were a new failure.
                if !state.last_notified.lock().unwrap().insert(identity.clone()) {
                    continue;
                }
            }
            events.push(new_history_event(current, message, events.len()));
            if notification.is_some() {
                let notice = IncidentNotice {
                    key: current.key.clone(),
                    message: format!("{}: {}", current.name, message),
                };
                *state.pending_incident.lock().unwrap() = Some(notice.clone());
                show_card(&app);
                let _ = app.emit("cfvigil-incident", &notice);
            }
        }
    }
    progress.prior_deferred = deferred;
    let live_keys: HashSet<&str> = resources.iter().map(|row| row.key.as_str()).collect();
    progress.deferred_prior.retain(|key, _| live_keys.contains(key.as_str()));
    progress.worker_deployments.retain(|key, _| live_keys.contains(key.as_str()));
    for old in previous.iter().filter(|r| r.kind == "zone" && r.attempt_id == "waf-block-spike") {
        if verified_zones.contains(&old.key) && !resources.iter().any(|r| r.key == old.key) {
                state.last_notified.lock().unwrap().remove(&format!("{}:waf-spike", old.key));
                events.push(new_history_event(old, msg::EVENT_WAF_RECOVERY, events.len()));
        }
    }
    if !events.is_empty() {
        let mut history = state.history.lock().unwrap();
        history.splice(0..0, events);
        history.truncate(500);
        if account_history_filename(&config.account_id).is_some_and(|filename| write_json(&app, &filename, &*history).is_err()) {
            eprintln!("CFVigil: could not persist event history");
        }
        let _ = app.emit("cfvigil-history-changed", ());
    }
    // Persist only active security/runtime incidents and a bounded set of
    // notification identities. Normal green resources are never rehydrated
    // from disk as verified after restart.
    let next_journal = {
        let notified = state.last_notified.lock().unwrap();
        IncidentJournal::snapshot(&config.account_id, &resources, &notified)
    };
    let mut saved = state.journal.lock().unwrap();
    if *saved != next_journal {
        if write_json(&app, "incident-state.json", &next_journal).is_ok() {
            *saved = next_journal;
        } else {
            eprintln!("CFVigil: could not persist the incident journal");
        }
    }
    catalog_available && !budget.blocked()
}

#[derive(Debug, PartialEq, Eq)]
enum PollAttempt {
    Completed(bool),
    Superseded,
    Closed,
}

async fn await_poll_attempt<F: std::future::Future<Output = bool>>(
    changes: &mut tokio::sync::watch::Receiver<u64>,
    refresh: F,
) -> PollAttempt {
    // Drop the owned refresh future in place before another poll starts.
    // Prefer a waiting revision change over a simultaneously ready scan.
    tokio::select! {
        biased;
        update = changes.changed() => {
            if update.is_ok() { PollAttempt::Superseded } else { PollAttempt::Closed }
        }
        result = refresh => PollAttempt::Completed(result),
    }
}

fn run_polling(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        let mut changes = app.state::<AppState>().poll_refresh.subscribe();
        let mut failures = 0u32;
        let mut progress = PollProgress::default();
        loop {
            // A settings update wakes the same poller and cancels its
            // outstanding obsolete network future before the next cycle.
            let _ = *changes.borrow_and_update();
            let budget = ApiBudget::new();
            match await_poll_attempt(&mut changes, refresh_once(app.clone(), &budget, &mut progress)).await {
                PollAttempt::Completed(true) => failures = 0,
                PollAttempt::Completed(false) => failures = failures.saturating_add(1),
                PollAttempt::Superseded => { failures = 0; continue; }
                PollAttempt::Closed => break,
            }
            let interval = app.state::<AppState>().config.lock().unwrap().refresh_seconds;
            let delay = poll_delay(interval, failures)
                .max(Duration::from_secs(budget.retry_after_seconds()));
            tokio::select! {
                _ = tokio::time::sleep(delay) => {},
                update = changes.changed() => {
                    if update.is_err() { break; }
                }
            }
        }
    });
}

#[cfg(target_os = "linux")]
fn configure_gdk_for_native_wayland() {
    // RepoTicker root-cause fix: an inherited GDK_BACKEND=x11 inside KDE
    // Wayland creates an XWayland card (minimum ~200px, recentering and no
    // layer-shell position persistence). Choose before Tauri initializes GTK.
    // An actual X11 session must keep its original backend.
    let session_is_wayland = std::env::var("XDG_SESSION_TYPE")
        .is_ok_and(|value| value.eq_ignore_ascii_case("wayland"));
    let has_wayland_display = std::env::var("WAYLAND_DISPLAY")
        .is_ok_and(|value| !value.trim().is_empty());
    if session_is_wayland && has_wayland_display {
        std::env::set_var("GDK_BACKEND", "wayland");
    }
}

/// Use one branded Tauri icon for ALL system-managed windows. KDE's
/// titlebar otherwise falls back to the generic WebKit/Tauri application icon.
fn install_window_icons(app: &tauri::App) {
    // Explicitly apply the *same* committed icon to the GTK window:
    // the WebView favicon and Tauri tray image do not establish the
    // window-manager icon for History and About on every KDE backend.
    #[cfg(target_os = "linux")]
    {
        use gtk::gdk_pixbuf::prelude::*;
        use gtk::prelude::*;
        let loader = gtk::gdk_pixbuf::PixbufLoader::new();
        if loader.write(include_bytes!("../icons/icon.png")).is_ok()
            && loader.close().is_ok() {
            if let Some(pixbuf) = loader.pixbuf() {
                for label in ["main", "settings", "history", "about"] {
                    if let Some(window) = app.get_webview_window(label) {
                        if let Ok(native) = window.gtk_window() {
                            native.set_icon(Some(&pixbuf));
                        }
                    }
                }
            }
        }
    }
    if let Some(icon) = app.default_window_icon().cloned() {
        for label in ["main", "settings", "history", "about"] {
            if let Some(window) = app.get_webview_window(label) {
                if let Err(error) = window.set_icon(icon.clone()) {
                    eprintln!("CFVigil could not set {label} window icon: {error}");
                }
            }
        }
    } else {
        eprintln!("CFVigil application icon is missing from bundled resources");
    }
    #[cfg(target_os = "linux")]
    {
        use gtk::prelude::*;
        // KDE may resolve a desktop-entry Icon= name instead of the pixbuf,
        // particularly for Wayland's app-id window/task-switcher resolution.
        for label in ["main", "settings", "history", "about"] {
            if let Some(window) = app.get_webview_window(label) {
                if let Ok(native) = window.gtk_window() {
                    native.set_icon_name(Some("cfvigil"));
                }
            }
        }
    }
}

fn main() {
    #[cfg(feature = "flatpak-portal")]
    if !flatpak_portal::initialize() {
        eprintln!("CFVigil Flatpak startup environment unavailable");
        std::process::exit(1);
    }
    #[cfg(target_os = "linux")]
    configure_gdk_for_native_wayland();

    let builder = tauri::Builder::default();
    #[cfg(not(feature = "flatpak-portal"))]
    let builder = builder.plugin(tauri_plugin_autostart::Builder::new().build());
    builder.setup(|app| {
            // Explicitly brand History, Settings, About and the main window.
            install_window_icons(app);
            let handle = app.handle().clone();
            let locale = read_json::<LanguagePreference>(&handle, "language.json")
                .map_err(std::io::Error::other)?;
            let settings = read_json::<Config>(&handle, "settings.json")
                .map_err(std::io::Error::other)?;
            let stored = read_json::<IncidentJournal>(&handle, "incident-state.json")
                .map_err(std::io::Error::other)?;
            let history = load_account_history(&handle, &settings.value.account_id, true)
                .map_err(std::io::Error::other)?;
            let catalog = read_json::<ResourceCatalogCache>(&handle, "resource-catalog.json")
                .map_err(std::io::Error::other)?;
            let storage_warning = settings.quarantined || stored.quarantined
                || history.quarantined || locale.quarantined || catalog.quarantined;
            let language = language::sanitize(locale.value);
            let journal = stored.value.restore(&settings.value.account_id);
            let pending_initial_sync = !settings.value.account_id.is_empty();
            // Render last known resource names before the first network call.
            // Every cached resource is unverified; active incidents in the
            // journal take precedence and preserve their dedup identities.
            let mut initial_resources = journal.active.clone();
            for stale in catalog.value.show_stale(&settings.value.account_id) {
                if !initial_resources.iter().any(|existing| existing.key == stale.key) {
                    initial_resources.push(stale);
                }
            }
            initial_resources.sort_by(|a,b| a.name.cmp(&b.name));
            let (poll_refresh, _receiver) = tokio::sync::watch::channel(0u64);
            app.manage(AppState {
                provider_warnings: Mutex::new(Vec::new()),
                config: Mutex::new(settings.value),
                language: Mutex::new(language.clone()),
                resources: Mutex::new(initial_resources),
                history: Mutex::new({
                    let mut events = history.value;
                    events.truncate(500);
                    normalize_history(&mut events);
                    events
                }),
                last_notified: Mutex::new(NotificationWindow::from_ids(journal.notified.clone())),
                journal: Mutex::new(journal),
                pending_incident: Mutex::new(None),
                ready: AtomicBool::new(false),
                pending: AtomicBool::new(pending_initial_sync),
                refresh_lock: tokio::sync::Mutex::new(()),
                #[cfg(feature = "flatpak-portal")]
                settings_lock: tokio::sync::Mutex::new(()),
                config_revision: AtomicU64::new(0),
                poll_refresh,
                storage_warning,
            });
            #[cfg(target_os = "linux")]
            {
                linux_surface::install(app)?;
                linux_settings::install(app)?;
                // Always log the backend, including fallback. No secrets.
                eprintln!(
                    "CFVigil surface mode={} session={} wayland_display={} gdk_backend={}",
                    if linux_surface::enabled() { "gtk-layer-shell" } else { "tauri-fallback" },
                    std::env::var("XDG_SESSION_TYPE").unwrap_or_else(|_| "unknown".into()),
                    std::env::var_os("WAYLAND_DISPLAY").is_some(),
                    std::env::var("GDK_BACKEND").unwrap_or_else(|_| "default".into())
                );
                linux_tray::install(app)?;
            }
            #[cfg(target_os = "windows")]
            windows_card::install(app)?;
            #[cfg(not(target_os = "linux"))]
            {
            let menu = translated_tray_menu(app.handle(), &language.locale)?;
            let icon = app.default_window_icon().cloned()
                .unwrap_or_else(|| Image::new_owned(vec![50,50,50,255],1,1));
            TrayIconBuilder::with_id("cfvigil")
                .icon(icon)
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "open" => show_card(app),
                    "history" => show_window(app, "history"),
                    "settings" => show_window(app, "settings"),
                    "about" => show_window(app, "about"),
                    "quit" => app.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event {
                        #[cfg(target_os = "windows")]
                        if tray.app_handle().get_webview_window("main")
                            .is_some_and(|window| window.is_visible().unwrap_or(false)) {
                            hide_card(tray.app_handle().clone());
                        } else {
                            show_card(tray.app_handle());
                        }
                    }
                })
                .build(app)?;
            }
            update_native_language(&handle, &language.locale);
            run_polling(handle);
            Ok(())
        })
        .on_window_event(|window, event| {
            #[cfg(target_os = "windows")]
            if window.label() == "main" {
                windows_card::on_window_event(window, event);
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                if window.label() == "main" {
                    hide_card(window.app_handle().clone());
                } else {
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_settings,
            get_token_status,
            get_language,
            set_language,
            get_autostart,
            save_settings,
            get_snapshot,
            acknowledge_incident,
            get_history,
            get_app_version,
            open_about_website,
            open_about_source,
            hide_card,
            set_card_expanded,
            start_card_drag,
            stop_card_drag,
            fit_settings,
            start_settings_drag,
            start_about_drag,
            open_resource,
            open_history_event,
        ])
        .run(tauri::generate_context!())
        .expect("CFVigil startup failed");
}

#[cfg(test)]
mod security_tests {
    use super::trusted_dashboard_url;

    #[test]
    fn migrates_legacy_json_history_and_opens_exact_attempt() {
        let json = r#"[{"at":"2026-10-23T10:00:00Z","key":"worker:alpha",
            "name":"alpha","message":"Latest Cloudflare build/deployment failed",
            "url":"https://dash.cloudflare.com/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/workers/services/view/alpha/production/builds/11111111-1111-4111-8111-111111111111"},
            {"at":"2026-10-23T10:01:00Z","key":"worker:alpha",
            "name":"alpha","message":"Latest Cloudflare deployment succeeded",
            "url":"https://dash.cloudflare.com/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/workers/services/view/alpha/production/builds/22222222-2222-4222-8222-222222222222"}]"#;
        let mut history: Vec<super::HistoryEvent> = serde_json::from_str(json).unwrap();
        super::normalize_history(&mut history);
        assert_eq!(history.len(), 2);
        assert_ne!(history[0].id, history[1].id);
        assert_eq!(history[0].category, "incident");
        assert_eq!(history[1].category, "update");
        let first = super::history_url(&history, &history[0].id).unwrap();
        assert!(first.ends_with("/11111111-1111-4111-8111-111111111111"));
        let second = super::history_url(&history, &history[1].id).unwrap();
        assert!(second.ends_with("/22222222-2222-4222-8222-222222222222"));
        assert!(super::history_url(&history, "missing").is_err());
        assert_eq!(serde_json::to_value(&history).unwrap()[0]["id"], history[0].id);
    }

    #[test]
    fn historical_link_rejects_attacker_host_and_stores_recovery_kind() {
        let event = super::HistoryEvent {
            id: "event:1".into(), category: "incident".into(),
            at: "2026-10-23T10:00:00Z".into(), key: "worker:alpha".into(),
            name: "alpha".into(), message: "Failed".into(),
            url: "https://dash.cloudflare.com.evil.example/a".into(),
        };
        assert!(super::history_url(&[event], "event:1").is_err());
        let resource = super::cloudflare::Resource {
            key: "zone:example".into(), name: "example.net".into(), kind: "zone".into(),
            status: "failed".into(), changed_at: "".into(), attempt_id: "waf-block-spike".into(),
            url: "https://dash.cloudflare.com/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/example.net/security/analytics/events".into(),
            detail: "".into(),
        };
        let recovery = super::new_history_event(&resource, "WAF block spike cleared", 0);
        assert_eq!(recovery.category, "recovery");
        assert!(!recovery.id.is_empty());
    }

    #[test]
    fn provider_and_keyring_failures_invalidate_verified_status() {
        use super::*;
        let (poll_refresh, _rx) = tokio::sync::watch::channel(0u64);
        let previously_healthy = cloudflare::Resource {
            key: "worker:api".into(), name: "api".into(), kind: "worker".into(),
            status: "healthy".into(), changed_at: "2026-10-23T12:00:00Z".into(),
            attempt_id: "build-123".into(), url: "https://dash.cloudflare.com/x".into(),
            detail: "Latest Cloudflare Workers build".into(),
        };
        let state = AppState {
            provider_warnings: Mutex::new(Vec::new()),
            config: Mutex::new(Config {account_id:"a".repeat(32),refresh_seconds:60}),
            language: Mutex::new(LanguagePreference::default()),
            resources: Mutex::new(vec![previously_healthy]),
            history: Mutex::new(Vec::new()),
            last_notified: Mutex::new(NotificationWindow::default()),
            journal: Mutex::new(IncidentJournal::empty(&"a".repeat(32))),
            pending_incident: Mutex::new(None),
            ready: AtomicBool::new(true),
            pending: AtomicBool::new(false),
            refresh_lock: tokio::sync::Mutex::new(()),
            #[cfg(feature = "flatpak-portal")]
            settings_lock: tokio::sync::Mutex::new(()),
            config_revision: AtomicU64::new(0),
            poll_refresh,
            storage_warning: false,
        };
        invalidate_resources(&state, "Credentials unavailable");
        let snapshot = current_snapshot(&state);
        assert!(!snapshot.ready);
        assert!(snapshot.configured);
        assert_eq!(snapshot.resources.len(), 1);
        assert_eq!(snapshot.resources[0].status, "unknown");
        assert_eq!(snapshot.resources[0].detail, "Credentials unavailable");
        assert_eq!(snapshot.resources[0].attempt_id, "build-123");
    }

    #[test]
    fn an_unavailable_worker_catalog_keeps_only_its_old_rows_grey() {
        use super::*;
        let old_worker = cloudflare::Resource {
            key: "worker:alpha".into(), name: "alpha".into(), kind: "worker".into(),
            status: "failed".into(), changed_at: "2026-10-23T12:00:00Z".into(),
            attempt_id: "build-3".into(), url: "https://dash.cloudflare.com/example".into(),
            detail: "Latest build failed".into(),
        };
        let mut old_pages = old_worker.clone();
        old_pages.key = "pages:site".into();
        old_pages.kind = "pages".into();
        let mut actual = vec![old_pages.clone()];
        preserve_unverified_catalogs(&mut actual, &[old_worker.clone(),old_pages], false, true);
        assert_eq!(actual.len(),2);
        assert_eq!(actual[0].status,"failed");
        assert_eq!(actual[1].key,"worker:alpha");
        assert_eq!(actual[1].status,"unknown");
        assert_eq!(actual[1].attempt_id,"build-3");
        preserve_unverified_catalogs(&mut actual, &[old_worker], false, true);
        assert_eq!(actual.len(),2);
    }

    #[test]
    fn only_verified_waf_zones_can_recover() {
        use super::*;
        let make = |key: &str| cloudflare::Resource {
            key: key.into(), name: key.into(), kind: "zone".into(),
            status: "failed".into(), changed_at: "2026-10-23T12:00:00Z".into(),
            attempt_id: "waf-block-spike".into(),
            url: "https://dash.cloudflare.com/example".into(),
            detail: "WAF blocks spiking".into(),
        };
        let old = vec![make("zone:ok"), make("zone:offline")];
        let verified = HashSet::from(["zone:ok".to_owned()]);
        let retained = preserved_waf(&old, &verified);
        assert_eq!(retained.len(),1);
        assert_eq!(retained[0].key,"zone:offline");
        assert_eq!(retained[0].status,"unknown");
        assert_eq!(retained[0].attempt_id,"waf-block-spike");
        assert_eq!(preserved_waf(&old, &HashSet::new()).len(),2);
    }

    #[test]
    fn startup_only_changes_never_repoll_cloudflare() {
        use super::*;
        let original = Config { account_id: "a".repeat(32), refresh_seconds: 180 };
        let current = original.clone();
        assert!(!needs_refresh(&original, &current, false));
        assert!(needs_refresh(&original, &current, true));
        let changed = Config { account_id: "b".repeat(32), refresh_seconds: 180 };
        assert!(needs_refresh(&original, &changed, false));
        let shorter = Config { account_id: "a".repeat(32), refresh_seconds: 60 };
        assert!(needs_refresh(&original, &shorter, false));
    }

    #[test]
    fn only_exact_cloudflare_dashboard_host_is_accepted() {
        assert!(trusted_dashboard_url("https://dash.cloudflare.com/0123/workers"));
        assert!(trusted_dashboard_url("https://dash.cloudflare.com/0123/example.com/security/analytics/events?action=block"));
        assert!(!trusted_dashboard_url("http://dash.cloudflare.com/workers"));
        assert!(!trusted_dashboard_url("https://dash.cloudflare.com.evil.example/path"));
        assert!(!trusted_dashboard_url("https://dash.cloudflare.com@evil.example/path"));
        assert!(!trusted_dashboard_url("https://evil@dash.cloudflare.com/path"));
        assert!(!trusted_dashboard_url("https://dash.cloudflare.com:8443/path"));
        assert!(!trusted_dashboard_url("https://dash.cloudflare.com:443/path"));
        assert!(!trusted_dashboard_url("https://example.com/dash.cloudflare.com"));
        assert!(!trusted_dashboard_url("javascript:alert(1)"));
        assert!(!trusted_dashboard_url(""));
    }
}


#[cfg(test)]
mod settings_effect_tests {
    use super::*;
    use std::cell::Cell;

    fn prior() -> Config {
        Config { account_id: "a".repeat(32), refresh_seconds: 180 }
    }

    #[test]
    fn locale_only_and_interval_only_changes_do_not_touch_os_keyring() {
        let existing = prior();
        for requested in [
            existing.account_id.clone(),
            String::new()
        ] {
            if requested.is_empty() { continue; }
            assert!(matches!(
                credential_action(&existing, &requested, None),
                CredentialAction::None
            ));
        }
        assert!(!needs_refresh(&existing, &existing, false));
        assert!(needs_refresh(&existing, &Config {
            account_id: existing.account_id.clone(), refresh_seconds: 60
        }, false),"interval change refreshes without keyring read");
    }

    #[test]
    fn changing_account_without_new_token_requires_explicit_new_secret() {
        let old = prior();
        assert!(matches!(
            credential_action(&old, &"b".repeat(32), None),
            CredentialAction::RequireNewToken
        ));
        assert!(matches!(
            credential_action(&old, "", None),
            CredentialAction::Disconnect
        ));
        assert!(needs_refresh(&old, &Config {
            account_id: "b".repeat(32), refresh_seconds: old.refresh_seconds
        }, false));
    }

    #[test]
    fn explicit_token_replacement_is_selected_exactly_once_even_when_account_unchanged() {
        let old=prior();
        for account in [old.account_id.clone(), "b".repeat(32)] {
            match credential_action(&old, &account, Some("secret-not-logged".into())) {
                CredentialAction::Replace(value) => {
                    assert_eq!(value,"secret-not-logged");
                }
                _ => panic!("explicit replacement cannot be omitted"),
            }
        }
        assert!(needs_refresh(&old, &old, true));
        assert!(matches!(credential_action(&old, &old.account_id, None),
            CredentialAction::None));
    }

    #[test]
    fn no_autostart_change_does_not_even_query_os_registration() {
        let reads=Cell::new(0u32);
        let writes=Cell::new(0u32);
        let result=apply_autostart(None,
            || { reads.set(reads.get()+1); Err("read unavailable".into()) },
            |_| { writes.set(writes.get()+1); Err("unexpected write".into()) });
        assert!(result.is_ok());
        assert_eq!(reads.get(),0);
        assert_eq!(writes.get(),0);
    }

    #[test]
    fn unchanged_autostart_flag_is_idempotent_and_never_reapplied() {
        for desired in [true,false] {
            let changes=Cell::new(0u32);
            let result=apply_autostart(Some(desired),
                || Ok(desired),
                |_| { changes.set(changes.get()+1); Ok(()) });
            assert_eq!(result,Ok(()));
            assert_eq!(changes.get(),0);
        }
    }

    #[test]
    fn enabled_and_disabled_registration_are_applied_only_when_needed() {
        for (existing,desired) in [(false,true),(true,false)] {
            let changes=Cell::new(0u32);
            let changed_to=Cell::new(None);
            let result=apply_autostart(Some(desired),
                || Ok(existing),
                |value| {
                    changes.set(changes.get()+1);
                    changed_to.set(Some(value));
                    Ok(())
                });
            assert!(result.is_ok());
            assert_eq!(changes.get(),1);
            assert_eq!(changed_to.get(),Some(desired));
        }
    }

    #[test]
    fn autostart_read_denial_prevents_os_mutation_and_preserves_error() {
        let mutations=Cell::new(0u32);
        let error="OS autostart read denied";
        let result=apply_autostart(Some(true),
            || Err(error.into()),
            |_| { mutations.set(mutations.get()+1); Ok(()) });
        assert_eq!(result,Err(error.into()));
        assert_eq!(mutations.get(),0);
    }

    #[test]
    fn autostart_write_denial_is_reported_without_second_write_attempt() {
        let writes=Cell::new(0u32);
        let error="OS autostart update denied";
        let result=apply_autostart(Some(false),
            || Ok(true),
            |_| { writes.set(writes.get()+1); Err(error.into()) });
        assert_eq!(result,Err(error.into()));
        assert_eq!(writes.get(),1);
    }

    #[test]
    fn settings_locale_changes_do_not_trigger_cloudflare_polling() {
        let old=prior();
        let locale_only=old.clone();
        assert!(!needs_refresh(&old,&locale_only,false));
        assert!(matches!(
            credential_action(&old,&locale_only.account_id,None),
            CredentialAction::None
        ));
        let token_replaced=needs_refresh(&old,&locale_only,true);
        assert!(token_replaced);
    }
    #[test]
    fn connection_transition_never_restores_previous_account_after_initial_barrier() {
        use std::cell::RefCell;
        for failure in ["none", "barrier", "barrier-and-erase", "erase", "prepare", "write", "commit"] {
            let previous = prior();
            let next = Config { account_id: "b".repeat(32), refresh_seconds: 300 };
            let persisted = RefCell::new(previous.account_id.clone());
            let active = RefCell::new(previous.account_id.clone());
            let secret = RefCell::new(Some("previous-synthetic"));
            let trace = RefCell::new(Vec::new());
            let result = commit_credential_transition(
                CredentialAction::Replace("new-synthetic".into()), &previous, &next,
                |config| {
                    let step = if config.account_id.is_empty() { "barrier" } else { "commit" };
                    trace.borrow_mut().push(step);
                    if failure == step || (step == "barrier" && failure == "barrier-and-erase") { return Err(step.into()); }
                    *persisted.borrow_mut() = config.account_id.clone();
                    Ok(())
                },
                |config| {
                    trace.borrow_mut().push(if config.account_id.is_empty() { "disconnect" } else { "connect" });
                    *active.borrow_mut() = config.account_id.clone();
                },
                || {
                    trace.borrow_mut().push("erase");
                    if failure == "erase" || failure == "barrier-and-erase" { return Err("erase".into()); }
                    *secret.borrow_mut() = None;
                    Ok(())
                },
                |_| {
                    trace.borrow_mut().push("prepare");
                    if failure == "prepare" { return Err("prepare".into()); }
                    Ok(())
                },
                |value| {
                    trace.borrow_mut().push("write");
                    assert_eq!(value,"new-synthetic");
                    // Simulate even a partially successful native write.
                    *secret.borrow_mut() = Some("new-synthetic");
                    if failure == "write" { return Err("write".into()); }
                    Ok(())
                },
            );
            if failure == "none" {
                assert!(result.is_ok());
                assert_eq!(&*persisted.borrow(), &next.account_id);
                assert_eq!(&*active.borrow(), &next.account_id);
                assert_eq!(*secret.borrow(), Some("new-synthetic"));
                assert_eq!(&*trace.borrow(), &["barrier","disconnect","erase","prepare","write","commit","connect"]);
            } else if failure.starts_with("barrier") {
                assert!(result.is_err());
                assert_eq!(&*persisted.borrow(), &previous.account_id);
                assert!(active.borrow().is_empty());
                assert_eq!(&*trace.borrow(), &["barrier","disconnect","erase"]);
                assert_eq!(*secret.borrow(), if failure == "barrier" { None } else { Some("previous-synthetic") });
            } else {
                assert!(result.is_err());
                assert!(persisted.borrow().is_empty(),"{failure}");
                assert!(active.borrow().is_empty(),"{failure}");
                assert!(!trace.borrow().contains(&"connect"));
                if failure != "erase" { assert_eq!(*secret.borrow(), None, "{failure}"); }
            }
        }
    }

    #[test]
    fn explicit_disconnect_and_missing_replacement_token_never_reuse_existing_credentials() {
        use std::cell::RefCell;
        for (next_id, action, expected_ok) in [
            (String::new(), CredentialAction::Disconnect, true),
            ("b".repeat(32), CredentialAction::RequireNewToken, false),
        ] {
            let previous = prior();
            let next = Config { account_id: next_id, refresh_seconds: 180 };
            let steps = RefCell::new(Vec::new());
            let result = commit_credential_transition(action, &previous, &next,
                |config| { assert!(config.account_id.is_empty()); steps.borrow_mut().push("persist-empty"); Ok(()) },
                |config| { assert!(config.account_id.is_empty()); steps.borrow_mut().push("disconnect"); },
                || { steps.borrow_mut().push("erase"); Ok(()) },
                |_| panic!("unauthorized prepare"), |_| panic!("unauthorized secret write"));
            assert_eq!(result.is_ok(), expected_ok);
            assert_eq!(&*steps.borrow(), &["persist-empty","disconnect","erase"]);
        }
    }

    #[test]
    fn unchanged_connection_never_touches_keyring_or_persistence() {
        let config = prior();
        assert_eq!(commit_credential_transition(CredentialAction::None, &config, &config,
            |_| panic!("persist"), |_| panic!("publish"), || panic!("erase"), |_| panic!("prepare"), |_| panic!("write")), Ok(()));
    }

    #[test]
    fn history_paths_are_bound_to_valid_canonical_account_identity() {
        assert_eq!(account_history_filename(&"A".repeat(32)), Some(format!("events.{}.json", "a".repeat(32))));
        assert_ne!(account_history_filename(&"a".repeat(32)), account_history_filename(&"b".repeat(32)));
        for invalid in ["", "../events.json", "not-an-account", "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"] {
            assert!(account_history_filename(invalid).is_none());
        }
    }

}


#[cfg(test)]
mod mode_b_partial_state_tests {
    use super::*;
    use std::sync::{Arc, Barrier};
    use std::thread;


    #[test]
    fn settings_change_drops_inflight_scan_before_new_attempt() {
        tauri::async_runtime::block_on(async {
            let (sender, mut changes) = tokio::sync::watch::channel(0u64);
            let dropped = std::sync::atomic::AtomicBool::new(false);
            struct DropProof<'a>(&'a std::sync::atomic::AtomicBool);
            impl Drop for DropProof<'_> {
                fn drop(&mut self) { self.0.store(true, Ordering::Release); }
            }
            let (started, waiting) = tokio::sync::oneshot::channel();
            let old = async {
                let _guard = DropProof(&dropped);
                started.send(()).unwrap();
                std::future::pending::<bool>().await
            };
            let change = async {
                waiting.await.unwrap();
                sender.send_modify(|current| *current += 1);
            };
            let (outcome, ()) = tokio::time::timeout(Duration::from_secs(2), async {
                tokio::join!(await_poll_attempt(&mut changes, old), change)
            }).await.expect("obsolete scan must not wait for provider completion");
            assert_eq!(outcome, PollAttempt::Superseded);
            assert!(dropped.load(Ordering::Acquire));
            let next = await_poll_attempt(&mut changes, async { true }).await;
            assert_eq!(next, PollAttempt::Completed(true));
            drop(sender);
            assert_eq!(await_poll_attempt(&mut changes, std::future::pending()).await, PollAttempt::Closed);
        });
    }


    #[test]
    fn obsolete_http_request_is_cancelled_before_following_request() {
        use std::io::Read;
        use std::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let (accepted, ready) = tokio::sync::oneshot::channel();
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            socket.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let mut headers = Vec::new();
            let mut byte = [0u8; 1];
            while !headers.ends_with(b"\r\n\r\n") {
                assert!(headers.len() < 8192);
                socket.read_exact(&mut byte).unwrap();
                headers.push(byte[0]);
            }
            accepted.send(()).unwrap();
            // The test provider never sends response headers. Cancelling its
            // only request should close the incomplete HTTP/1 connection.
            socket.read(&mut byte).unwrap() == 0
        });
        tauri::async_runtime::block_on(async {
            let (sender, mut changes) = tokio::sync::watch::channel(0u64);
            let subsequent = std::sync::atomic::AtomicBool::new(false);
            let old = async {
                let client = reqwest::Client::builder().no_proxy()
                    .timeout(Duration::from_secs(8)).build().unwrap();
                let _ = client.get(format!("http://{address}/synthetic")).send().await;
                subsequent.store(true, Ordering::Release);
                true
            };
            let change = async {
                ready.await.unwrap();
                sender.send_modify(|current| *current += 1);
            };
            let (outcome, ()) = tokio::time::timeout(Duration::from_secs(3), async {
                tokio::join!(await_poll_attempt(&mut changes, old), change)
            }).await.expect("obsolete HTTP request must stop promptly");
            assert_eq!(outcome, PollAttempt::Superseded);
            assert!(!subsequent.load(Ordering::Acquire));
            assert_eq!(await_poll_attempt(&mut changes, async { true }).await, PollAttempt::Completed(true));
        });
        assert!(server.join().unwrap());
    }

    #[test]
    fn new_build_failure_and_verified_runtime_recovery_both_survive() {
        let mut progress = PollProgress::default();
        progress.begin_revision(1);
        let stable = resource("worker", "synthetic", "healthy", "attempt-a");
        let spike = resource("worker", "synthetic", "failed", "runtime-error-spike");
        let failed = resource("worker", "synthetic", "failed", "attempt-b");
        assert!(progress.transition_events(None, &stable, Some(&stable), false, true).is_empty());
        assert_eq!(progress.transition_events(Some(&stable), &spike, Some(&stable), false, false)
            .iter().map(|(_, m)| *m).collect::<Vec<_>>(), vec![msg::EVENT_RUNTIME_SPIKE]);
        let events = progress.transition_events(Some(&spike), &failed, Some(&failed), false, true);
        assert_eq!(events.iter().map(|(_, m)| *m).collect::<Vec<_>>(),
            vec![msg::EVENT_RUNTIME_RECOVERY, msg::EVENT_BUILD_FAILURE]);
        assert_eq!(incident_policy::notification_identity(events[1].0, events[1].1),
            Some("worker:synthetic:failed:attempt-b".into()));
        assert!(progress.transition_events(Some(&failed), &failed, Some(&failed), false, true).is_empty());
    }

    #[test]
    fn ongoing_runtime_spike_does_not_hide_or_repeat_verified_deployment_events() {
        let mut progress = PollProgress::default();
        progress.begin_revision(1);
        let stable = resource("worker", "synthetic", "healthy", "attempt-a");
        let spike = resource("worker", "synthetic", "failed", "runtime-error-spike");
        let building = resource("worker", "synthetic", "deploying", "attempt-b");
        let failed = resource("worker", "synthetic", "failed", "attempt-b");
        let unavailable = resource("worker", "synthetic", "unknown", "");
        assert!(progress.transition_events(None, &stable, Some(&stable), false, true).is_empty());
        let appeared = progress.transition_events(Some(&stable), &spike, Some(&building), false, false);
        assert_eq!(appeared.iter().map(|(_, m)| *m).collect::<Vec<_>>(),
            vec![msg::EVENT_RUNTIME_SPIKE, msg::EVENT_BUILD_STARTED]);
        assert!(progress.transition_events(Some(&spike), &spike, Some(&unavailable), true, false).is_empty());
        let failure = progress.transition_events(Some(&spike), &spike, Some(&failed), false, false);
        assert_eq!(failure.len(), 1);
        assert_eq!(failure[0].1, msg::EVENT_BUILD_FAILURE);
        assert_eq!(incident_policy::notification_identity(failure[0].0, failure[0].1),
            Some("worker:synthetic:failed:attempt-b".into()));
        let history = new_history_event(failure[0].0, failure[0].1, 0);
        assert_eq!(history.category, "incident");
        assert_eq!(history.url, failed.url);
        assert!(progress.transition_events(Some(&spike), &spike, Some(&failed), false, false).is_empty());
        let recovered = progress.transition_events(Some(&spike), &failed, Some(&failed), false, true);
        assert_eq!(recovered.iter().map(|(_, m)| *m).collect::<Vec<_>>(),
            vec![msg::EVENT_RUNTIME_RECOVERY]);

        progress.begin_revision(2);
        // Rehydrated spike cannot establish an unknown old deployment.
        let first = progress.transition_events(Some(&spike), &failed, Some(&failed), false, true);
        assert_eq!(first.iter().map(|(_, m)| *m).collect::<Vec<_>>(),
            vec![msg::EVENT_RUNTIME_RECOVERY]);
    }

    #[test]
    fn planned_deferral_does_not_repeat_existing_deployment_events() {
        let mut progress = PollProgress::default();
        progress.begin_revision(1);
        let healthy = resource("worker", "synthetic", "healthy", "attempt-a");
        let mut deferred = resource("worker", "synthetic", "unknown", "");
        deferred.detail = msg::DATA_STALE.into();
        let old = progress.transition_baseline(Some(&healthy), &deferred, true).unwrap();
        assert_eq!(incident_policy::describe_transition(&old, &deferred, false), None);
        let old = progress.transition_baseline(Some(&deferred), &healthy, false).unwrap();
        assert_eq!(incident_policy::describe_transition(&old, &healthy, false), None);

        let deploying = resource("worker", "synthetic", "deploying", "attempt-b");
        progress.transition_baseline(Some(&deploying), &deferred, true);
        let failed = resource("worker", "synthetic", "failed", "attempt-b");
        let old = progress.transition_baseline(Some(&deferred), &failed, false).unwrap();
        assert_eq!(incident_policy::describe_transition(&old, &failed, false), Some(msg::EVENT_BUILD_FAILURE));

        progress.transition_baseline(Some(&failed), &deferred, true);
        progress.begin_revision(2);
        let old = progress.transition_baseline(Some(&deferred), &healthy, false).unwrap();
        assert_eq!(old.status, "unknown");
    }

    #[test]
    fn deferred_deployment_prior_never_overrides_runtime_recovery_evidence() {
        let mut progress = PollProgress::default();
        let healthy = resource("worker", "synthetic", "healthy", "attempt-a");
        let deferred = resource("worker", "synthetic", "unknown", "");
        progress.transition_baseline(Some(&healthy), &deferred, true);
        let spike = resource("worker", "synthetic", "unknown", "runtime-error-spike");
        let old = progress.transition_baseline(Some(&spike), &deferred, true).unwrap();
        assert_eq!(incident_policy::describe_transition(&old, &deferred, true), Some(msg::EVENT_RUNTIME_RECOVERY));
    }

    fn resource(kind: &str, name: &str, state: &str, attempt: &str) -> Resource {
        Resource {
            key: format!("{kind}:{name}"), name: name.into(), kind: kind.into(),
            status: state.into(), changed_at: "2026-10-26T12:00:00Z".into(),
            attempt_id: attempt.into(),
            detail: "previous verified attempt".into(),
            url: "https://dash.cloudflare.com/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa".into()
        }
    }

    #[test]
    fn independent_workers_pages_catalog_flags_preserve_only_unverified_old_rows() {
        let previous=[
            resource("worker","w","failed","b1"),
            resource("pages","p","healthy","d1"),
        ];
        for (workers_ok,pages_ok,expected_old) in [
            (true,true,Vec::<&str>::new()),
            (false,true,vec!["worker:w"]),
            (true,false,vec!["pages:p"]),
            (false,false,vec!["worker:w","pages:p"])
        ] {
            let mut now=Vec::new();
            preserve_unverified_catalogs(&mut now,&previous,workers_ok,pages_ok);
            let keys=now.iter().map(|r|r.key.as_str()).collect::<Vec<_>>();
            assert_eq!(keys,expected_old,"workers={workers_ok} pages={pages_ok}");
            for r in &now {
                assert_eq!(r.status,"unknown");
                assert_eq!(r.detail,msg::DATA_CATALOG_UNAVAILABLE);
            }
            assert_eq!(now.len(),expected_old.len());
        }
    }

    #[test]
    fn verified_pages_and_worker_attempts_are_never_overwritten_by_old_catalog_data() {
        let old=[
            resource("worker","w","failed","old-b1"),
            resource("pages","p","failed","old-d1")
        ];
        let verified=[
            resource("worker","w","deploying","new-b2"),
            resource("pages","p","healthy","new-d2")
        ];
        for workers_ok in [false,true] {
            for pages_ok in [false,true] {
                let mut now=verified.to_vec();
                preserve_unverified_catalogs(&mut now,&old,workers_ok,pages_ok);
                assert_eq!(now,verified,"do not duplicate or revert current rows");
            }
        }
    }

    #[test]
    fn partial_waf_response_never_mislabels_unverified_zone_as_recovered() {
        let old=[
            resource("zone","alpha","failed","waf-block-spike"),
            resource("zone","beta","failed","waf-block-spike"),
            resource("zone","gamma","failed","waf-block-spike"),
            resource("worker","other","failed","runtime-error-spike")
        ];
        let verified=HashSet::from(["zone:alpha".to_string(),"zone:gamma".to_string()]);
        let retained=preserved_waf(&old,&verified);
        assert_eq!(retained.len(),1);
        assert_eq!(retained[0].key,"zone:beta");
        assert_eq!(retained[0].status,"unknown");
        assert_eq!(retained[0].attempt_id,"waf-block-spike");
        assert_eq!(retained[0].detail,msg::DATA_WAF_UNAVAILABLE);
        assert_eq!(preserved_waf(&old,&HashSet::new()).len(),3);
        assert!(preserved_waf(&old,&HashSet::from([
            "zone:alpha".into(),"zone:beta".into(),"zone:gamma".into()
        ])).is_empty());
    }

    #[test]
    fn all_stale_provider_replies_are_discarded_after_concurrent_settings_revision() {
        let revision=Arc::new(AtomicU64::new(6));
        let acquired=revision.load(Ordering::Acquire);
        let barrier=Arc::new(Barrier::new(2));
        let writer=Arc::clone(&revision);
        let ready=Arc::clone(&barrier);
        let join=thread::spawn(move || {
            ready.wait();
            writer.fetch_add(1,Ordering::AcqRel);
            writer.load(Ordering::Acquire)
        });
        barrier.wait();
        let next=join.join().unwrap();
        assert_eq!(next,7);
        assert!(superseded_revision(&revision,acquired),
            "old-account Cloudflare response cannot be published");
        assert!(!superseded_revision(&revision,7),
            "the subsequent current-account response remains eligible");
        revision.fetch_add(1,Ordering::AcqRel);
        assert!(superseded_revision(&revision,7));
    }

    #[test]
    fn locale_only_change_and_noop_never_increment_provider_revision() {
        let config=Config {account_id:"a".repeat(32),refresh_seconds:180};
        let revision=AtomicU64::new(100);
        let before=revision.load(Ordering::Acquire);
        for replaced in [false] {
            if needs_refresh(&config,&config,replaced) {
                revision.fetch_add(1,Ordering::AcqRel);
            }
        }
        assert_eq!(revision.load(Ordering::Acquire),before);
        assert!(!superseded_revision(&revision,before));
        let newer=Config {account_id:config.account_id.clone(),refresh_seconds:300};
        if needs_refresh(&config,&newer,false) {
            revision.fetch_add(1,Ordering::AcqRel);
        }
        assert!(superseded_revision(&revision,before));
    }
}
