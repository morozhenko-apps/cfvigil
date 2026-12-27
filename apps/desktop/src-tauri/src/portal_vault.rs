//! Shared confidential file-vault operations for separately admitted
//! confined packages. Package identity/backend selection remains outside.
use std::collections::HashMap;

const PURPOSE: &str = "cloudflare-api-token-v1";

pub(crate) trait Vault {
    fn lookup(&self) -> Result<Option<String>, ()>;
    fn put(&self, secret: &str) -> Result<(), ()>;
    fn clear(&self) -> Result<(), ()>;
}

pub(crate) struct PortalVault {
    schema: &'static str,
}

impl PortalVault {
    pub(crate) fn new(schema: &'static str) -> Self {
        Self { schema }
    }

    fn schema(&self) -> libsecret::Schema {
        libsecret::Schema::new(
            self.schema,
            libsecret::SchemaFlags::NONE,
            HashMap::from([("purpose", libsecret::SchemaAttributeType::String)]),
        )
    }

    fn attributes() -> HashMap<&'static str, &'static str> {
        HashMap::from([("purpose", PURPOSE)])
    }
}

impl Vault for PortalVault {
    fn lookup(&self) -> Result<Option<String>, ()> {
        libsecret::password_lookup_sync(
            Some(&self.schema()),
            Self::attributes(),
            gtk::gio::Cancellable::NONE,
        )
        .map(|value| value.map(|secret| secret.to_string()))
        .map_err(|_| ())
    }

    fn put(&self, secret: &str) -> Result<(), ()> {
        libsecret::password_store_sync(
            Some(&self.schema()),
            Self::attributes(),
            Some(libsecret::COLLECTION_DEFAULT),
            "CFVigil Cloudflare token",
            secret,
            gtk::gio::Cancellable::NONE,
        )
        .map_err(|_| ())
    }

    fn clear(&self) -> Result<(), ()> {
        libsecret::password_clear_sync(
            Some(&self.schema()),
            Self::attributes(),
            gtk::gio::Cancellable::NONE,
        )
        .map_err(|_| ())
    }
}

pub(crate) fn verified_store(vault: &impl Vault, secret: &str) -> Result<(), ()> {
    vault.put(secret)?;
    if vault.lookup()?.as_deref() == Some(secret) {
        Ok(())
    } else {
        Err(())
    }
}

pub(crate) fn verified_erase(vault: &impl Vault) -> Result<(), ()> {
    vault.clear()?;
    if vault.lookup()?.is_none() {
        Ok(())
    } else {
        Err(())
    }
}
