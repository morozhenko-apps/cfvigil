//! Explicit Flatpak client mode. Never fall back to the host Secret Service
//! or accept libsecret's test overrides. Normal native and Snap builds keep
//! their separately reviewed storage identities.
use crate::{
    native_messages as msg,
    portal_vault::{self, PortalVault, Vault},
};
use std::{
    ffi::OsString,
    fs::File,
    io::Read,
    path::{Component, Path},
};

const APP_ID: &str = "com.morozhenko.cfvigil";
const SCHEMA: &str = "com.morozhenko.cfvigil.FlatpakCredentials";
const MAX_INFO_BYTES: usize = 64 * 1024;

fn application_identity(info: &str) -> bool {
    if info.len() > MAX_INFO_BYTES {
        return false;
    }
    let mut in_application = false;
    let mut seen_application = false;
    let mut app_name = None;
    for line in info.lines() {
        let line = line.trim();
        if line.starts_with('[') && line.ends_with(']') {
            in_application = line == "[Application]";
            if in_application {
                if seen_application {
                    return false;
                }
                seen_application = true;
            }
        } else if in_application {
            if let Some((key, value)) = line.split_once('=') {
                if key.trim() == "name" {
                    if app_name.is_some() {
                        return false;
                    }
                    app_name = Some(value.trim());
                }
            }
        }
    }
    app_name == Some(APP_ID)
}

fn valid_environment(
    info: &str,
    get: impl Fn(&str) -> Option<OsString>,
    initializing: bool,
) -> bool {
    if !application_identity(info)
        || [
            "SNAP",
            "SNAP_NAME",
            "SNAP_USER_COMMON",
            "SECRET_FILE_TEST_PASSWORD",
            "SECRET_FILE_TEST_PATH",
        ]
        .iter()
        .any(|name| get(name).is_some())
    {
        return false;
    }
    match get("SECRET_BACKEND") {
        Some(backend) if backend == "file" => (),
        None if initializing => (),
        _ => return false,
    }
    let Some(home) = get("HOME") else {
        return false;
    };
    let home = Path::new(&home);
    if !home.is_absolute()
        || home
            .components()
            .any(|c| matches!(c, Component::ParentDir | Component::CurDir))
    {
        return false;
    }
    let private = home.join(".var/app").join(APP_ID);
    [
        ("XDG_DATA_HOME", "data"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
    ]
    .into_iter()
    .all(|(name, child)| get(name).is_some_and(|path| Path::new(&path) == private.join(child)))
}

fn info() -> Option<String> {
    let file = File::open("/.flatpak-info").ok()?;
    let mut contents = String::new();
    file.take((MAX_INFO_BYTES + 1) as u64)
        .read_to_string(&mut contents)
        .ok()?;
    (contents.len() <= MAX_INFO_BYTES).then_some(contents)
}

/// Establish libsecret's file backend before Tauri, GTK or a worker thread
/// can initialize libsecret. Refuse an incorrect package or caller override.
pub(crate) fn initialize() -> bool {
    if !info().is_some_and(|info| valid_environment(&info, |name| std::env::var_os(name), true)) {
        return false;
    }
    std::env::set_var("SECRET_BACKEND", "file");
    valid_running_environment()
}

pub(crate) fn valid_running_environment() -> bool {
    info().is_some_and(|info| valid_environment(&info, |name| std::env::var_os(name), false))
}

fn open() -> Result<PortalVault, String> {
    if !valid_running_environment() {
        return Err(msg::ERROR_CREDENTIAL_STORE.into());
    }
    Ok(PortalVault::new(SCHEMA))
}

pub(crate) fn read() -> Result<Option<String>, String> {
    open()?.lookup().map_err(|_| msg::ERROR_TOKEN_LOCKED.into())
}

pub(crate) fn store(secret: &str) -> Result<(), String> {
    portal_vault::verified_store(&open()?, secret).map_err(|_| msg::ERROR_TOKEN_WRITE.into())
}

pub(crate) fn erase() -> Result<(), String> {
    portal_vault::verified_erase(&open()?).map_err(|_| msg::ERROR_TOKEN_DELETE.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    const INFO: &str =
        "[Application]\nname=com.morozhenko.cfvigil\n[Instance]\ninstance-id=fixture\n";

    fn env() -> HashMap<&'static str, OsString> {
        HashMap::from([
            ("HOME", "/fixture/home".into()),
            (
                "XDG_DATA_HOME",
                "/fixture/home/.var/app/com.morozhenko.cfvigil/data".into(),
            ),
            (
                "XDG_CONFIG_HOME",
                "/fixture/home/.var/app/com.morozhenko.cfvigil/config".into(),
            ),
            (
                "XDG_CACHE_HOME",
                "/fixture/home/.var/app/com.morozhenko.cfvigil/cache".into(),
            ),
            ("SECRET_BACKEND", "file".into()),
        ])
    }

    #[test]
    fn exact_application_identity_is_required() {
        assert!(application_identity(INFO));
        for invalid in [
            "",
            "[Instance]\nname=com.morozhenko.cfvigil\n",
            "[Application]\nname=com.example.other\n",
            "[Application]\nname=com.morozhenko.cfvigil.evil\n",
            "[Application]\nname=com.morozhenko.cfvigil\nname=com.morozhenko.cfvigil\n",
            "[Application]\nname=com.morozhenko.cfvigil\n[Application]\n",
            "[Application]\n[Instance]\nname=com.morozhenko.cfvigil\n",
        ] {
            assert!(!application_identity(invalid));
        }
        assert!(!application_identity(&format!(
            "{INFO}{}",
            "a".repeat(MAX_INFO_BYTES)
        )));
    }

    #[test]
    fn scoped_environment_is_required_for_every_operation() {
        let fixture = env();
        assert!(valid_environment(INFO, |k| fixture.get(k).cloned(), false));
        for name in fixture.keys() {
            let mut absent = fixture.clone();
            absent.remove(name);
            assert!(!valid_environment(INFO, |k| absent.get(k).cloned(), false));
            assert_eq!(
                valid_environment(INFO, |k| absent.get(k).cloned(), true),
                *name == "SECRET_BACKEND"
            );
        }
        for (name, value) in [
            ("HOME", "relative"),
            ("HOME", "/fixture/../home"),
            ("XDG_DATA_HOME", "/fixture/home/.local/share"),
            (
                "XDG_DATA_HOME",
                "/fixture/home/.var/app/com.example.other/data",
            ),
            ("XDG_CONFIG_HOME", "/fixture/home/.config"),
            ("XDG_CACHE_HOME", "/fixture/home/.cache"),
            ("SECRET_BACKEND", "service"),
            ("SECRET_BACKEND", ""),
            ("SECRET_FILE_TEST_PASSWORD", ""),
            ("SECRET_FILE_TEST_PATH", ""),
            ("SNAP", "/snap/cfvigil/current"),
            ("SNAP_NAME", "cfvigil"),
            ("SNAP_USER_COMMON", "/fixture/common"),
        ] {
            let mut bad = fixture.clone();
            bad.insert(name, value.into());
            for initializing in [false, true] {
                assert!(!valid_environment(
                    INFO,
                    |k| bad.get(k).cloned(),
                    initializing
                ));
            }
        }
    }
}
