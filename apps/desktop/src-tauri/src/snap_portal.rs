//! Dedicated confined-build credential adapter. The ordinary desktop build
//! never uses this backend. No fallback to a host vault or plaintext storage.
use crate::{
    native_messages as msg,
    portal_vault::{verified_erase, verified_store, PortalVault, Vault},
};
use std::{ffi::OsString, path::Path};

const SNAP_NAME: &str = "cfvigil";
const SCHEMA: &str = "com.morozhenko.cfvigil.SnapCredentials";

fn valid_portal_environment(get: impl Fn(&str) -> Option<OsString>) -> bool {
    if get("SNAP_NAME").as_deref() != Some(std::ffi::OsStr::new(SNAP_NAME))
        || get("SECRET_BACKEND").as_deref() != Some(std::ffi::OsStr::new("file"))
        || get("SECRET_FILE_TEST_PASSWORD").is_some()
        || get("SECRET_FILE_TEST_PATH").is_some()
    {
        return false;
    }
    let (Some(snap), Some(common), Some(data)) =
        (get("SNAP"), get("SNAP_USER_COMMON"), get("XDG_DATA_HOME"))
    else {
        return false;
    };
    let common = Path::new(&common);
    Path::new(&snap).is_absolute()
        && common.is_absolute()
        && Path::new(&data) == common.join(".local/share")
}

fn open() -> Result<PortalVault, String> {
    if !valid_portal_environment(|name| std::env::var_os(name)) {
        return Err(msg::ERROR_CREDENTIAL_STORE.into());
    }
    Ok(PortalVault::new(SCHEMA))
}

pub fn read() -> Result<Option<String>, String> {
    open()?.lookup().map_err(|_| msg::ERROR_TOKEN_LOCKED.into())
}

pub fn store(secret: &str) -> Result<(), String> {
    verified_store(&open()?, secret).map_err(|_| msg::ERROR_TOKEN_WRITE.into())
}

pub fn erase() -> Result<(), String> {
    verified_erase(&open()?).map_err(|_| msg::ERROR_TOKEN_DELETE.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{cell::RefCell, collections::HashMap};

    fn valid_env() -> HashMap<&'static str, OsString> {
        HashMap::from([
            ("SNAP_NAME", OsString::from("cfvigil")),
            ("SNAP", OsString::from("/snap/cfvigil/1")),
            (
                "SNAP_USER_COMMON",
                OsString::from("/fixture/snap/cfvigil/common"),
            ),
            (
                "XDG_DATA_HOME",
                OsString::from("/fixture/snap/cfvigil/common/.local/share"),
            ),
            ("SECRET_BACKEND", OsString::from("file")),
        ])
    }

    #[test]
    fn only_dedicated_snap_portal_environment_is_admitted() {
        let env = valid_env();
        assert!(valid_portal_environment(|key| env.get(key).cloned()));
        for name in env.keys() {
            let mut absent = env.clone();
            absent.remove(name);
            assert!(!valid_portal_environment(|key| absent.get(key).cloned()));
        }
        for (name, value) in [
            ("SNAP_NAME", "other"),
            ("SNAP", "relative"),
            ("SNAP_USER_COMMON", "relative"),
            ("XDG_DATA_HOME", "/fixture/elsewhere"),
            ("SECRET_BACKEND", "service"),
            ("SECRET_FILE_TEST_PASSWORD", ""),
            ("SECRET_FILE_TEST_PATH", ""),
        ] {
            let mut invalid = env.clone();
            invalid.insert(name, value.into());
            assert!(!valid_portal_environment(|key| invalid.get(key).cloned()));
        }
    }

    struct Fake {
        events: RefCell<Vec<&'static str>>,
        put: Result<(), ()>,
        clear: Result<(), ()>,
        lookup: Result<Option<String>, ()>,
    }

    impl Vault for Fake {
        fn lookup(&self) -> Result<Option<String>, ()> {
            self.events.borrow_mut().push("lookup");
            self.lookup.clone()
        }

        fn put(&self, _secret: &str) -> Result<(), ()> {
            self.events.borrow_mut().push("put");
            self.put
        }

        fn clear(&self) -> Result<(), ()> {
            self.events.borrow_mut().push("clear");
            self.clear
        }
    }

    #[test]
    fn store_reports_success_only_after_exact_readback() {
        for (put, lookup, expected, calls) in [
            (
                Ok(()),
                Ok(Some("fixture".into())),
                Ok(()),
                vec!["put", "lookup"],
            ),
            (
                Ok(()),
                Ok(Some("other".into())),
                Err(()),
                vec!["put", "lookup"],
            ),
            (Ok(()), Ok(None), Err(()), vec!["put", "lookup"]),
            (Ok(()), Err(()), Err(()), vec!["put", "lookup"]),
            (Err(()), Ok(None), Err(()), vec!["put"]),
        ] {
            let fake = Fake {
                events: RefCell::new(Vec::new()),
                put,
                clear: Ok(()),
                lookup,
            };
            assert_eq!(verified_store(&fake, "fixture"), expected);
            assert_eq!(*fake.events.borrow(), calls);
        }
    }

    #[test]
    fn erase_reports_success_only_after_confirmed_absence() {
        for (clear, lookup, expected, calls) in [
            (Ok(()), Ok(None), Ok(()), vec!["clear", "lookup"]),
            (
                Ok(()),
                Ok(Some("fixture".into())),
                Err(()),
                vec!["clear", "lookup"],
            ),
            (Ok(()), Err(()), Err(()), vec!["clear", "lookup"]),
            (Err(()), Ok(None), Err(()), vec!["clear"]),
        ] {
            let fake = Fake {
                events: RefCell::new(Vec::new()),
                put: Ok(()),
                clear,
                lookup,
            };
            assert_eq!(verified_erase(&fake), expected);
            assert_eq!(*fake.events.borrow(), calls);
        }
    }
}
