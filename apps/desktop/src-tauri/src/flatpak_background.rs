//! Package-specific login startup requests. The portal has no current-state
//! getter: only a user-initiated request can establish its immediate outcome.
use futures_util::StreamExt as _;
use std::{
    collections::HashMap,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};
use zbus::zvariant::{OwnedObjectPath, OwnedValue, Value};
use zbus::{message::Type, names::OwnedUniqueName, Connection, MatchRule, Message, MessageStream};

const PORTAL: &str = "org.freedesktop.portal.Desktop";
const DESKTOP: &str = "/org/freedesktop/portal/desktop";
const BACKGROUND: &str = "org.freedesktop.portal.Background";
const REQUEST: &str = "org.freedesktop.portal.Request";
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(120);
const LOOKUP_TIMEOUT: Duration = Duration::from_secs(25);
const CLOSE_TIMEOUT: Duration = Duration::from_secs(5);
static REQUEST_SEQUENCE: AtomicU64 = AtomicU64::new(0);

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum StartupOutcome {
    Granted,
    NotApproved,
    Unknown,
}

fn request_path(sender: &str, token: &str) -> Option<String> {
    let sender = sender.strip_prefix(':')?;
    if sender.is_empty()
        || !sender
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'.' || c == b'_')
        || token.is_empty()
        || !token
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_')
    {
        return None;
    }
    Some(format!(
        "{DESKTOP}/request/{}/{token}",
        sender.replace('.', "_")
    ))
}

fn response_outcome(
    requested: bool,
    code: u32,
    background: Option<bool>,
    autostart: Option<bool>,
) -> StartupOutcome {
    match (code, background, autostart) {
        (1, _, _) => StartupOutcome::NotApproved,
        (0, Some(background), Some(actual))
            if requested == actual && (!requested || background) =>
        {
            StartupOutcome::Granted
        }
        (0, Some(_), Some(_)) => StartupOutcome::NotApproved,
        _ => StartupOutcome::Unknown,
    }
}

// Activate/verify the interface before resolving the well-known portal name
// through the bus daemon. The subsequent signal and method are tied to the
// exact unique owner, not a local well-known-name match that cannot identify
// the sender or a new process that acquired the name later.
async fn portal_owner(connection: &Connection) -> Option<OwnedUniqueName> {
    let reply = connection
        .call_method(
            Some(PORTAL),
            DESKTOP,
            Some("org.freedesktop.DBus.Properties"),
            "Get",
            &(BACKGROUND, "version"),
        )
        .await
        .ok()?;
    let version_owner = reply.header().sender()?.to_owned();
    let version: OwnedValue = reply.body().deserialize().ok()?;
    if u32::try_from(version).ok()? < 1 {
        return None;
    }
    let reply = connection
        .call_method(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            Some("org.freedesktop.DBus"),
            "GetNameOwner",
            &(PORTAL,),
        )
        .await
        .ok()?;
    let owner: OwnedUniqueName = reply.body().deserialize().ok()?;
    (owner.as_str() == version_owner.as_str()).then_some(owner)
}

fn decode_response(
    response: &Message,
    owner: &str,
    expected: &str,
    enabled: bool,
) -> Option<StartupOutcome> {
    let header = response.header();
    if response.message_type() != Type::Signal
        || header.sender()?.as_str() != owner
        || header.path()?.as_str() != expected
        || header.interface()?.as_str() != REQUEST
        || header.member()?.as_str() != "Response"
    {
        return None;
    }
    let (code, mut result): (u32, HashMap<String, OwnedValue>) =
        response.body().deserialize().ok()?;
    let background = result
        .remove("background")
        .and_then(|v| bool::try_from(v).ok());
    let autostart = result
        .remove("autostart")
        .and_then(|v| bool::try_from(v).ok());
    Some(response_outcome(enabled, code, background, autostart))
}

async fn close_own_request(connection: &Connection, owner: &str, expected: &str) {
    // Close is best effort after an indeterminate call/timeout; it never
    // provides permission to retry or infer an accepted setting.
    let _ = tokio::time::timeout(
        CLOSE_TIMEOUT,
        connection.call_method(Some(owner), expected, Some(REQUEST), "Close", &()),
    )
    .await;
}

async fn request_response(
    connection: &Connection,
    owner: &str,
    expected: &str,
    token: &str,
    enabled: bool,
) -> Option<StartupOutcome> {
    let rule = MatchRule::builder()
        .msg_type(Type::Signal)
        .sender(owner)
        .ok()?
        .path(expected)
        .ok()?
        .interface(REQUEST)
        .ok()?
        .member("Response")
        .ok()?
        .build();
    // Subscribe before dispatch: a fast portal can emit Response before the
    // client sees the method reply. Do not retry on mismatched handles.
    let mut stream = MessageStream::for_match_rule(rule, connection, Some(4))
        .await
        .ok()?;
    let options = HashMap::from([
        ("handle_token", Value::from(token)),
        ("autostart", Value::from(enabled)),
    ]);
    // The portal uses the package desktop entry to launch the application.
    // No executable, argument list or host path is accepted from the UI.
    let reply = connection
        .call_method(
            Some(owner),
            DESKTOP,
            Some(BACKGROUND),
            "RequestBackground",
            &("", options),
        )
        .await
        .ok()?;
    if reply.header().sender()?.as_str() != owner {
        return None;
    }
    let handle: OwnedObjectPath = reply.body().deserialize().ok()?;
    if handle.as_str() != expected {
        return None;
    }
    let response = stream.next().await?.ok()?;
    decode_response(&response, owner, expected, enabled)
}

pub(crate) async fn request(enabled: bool) -> StartupOutcome {
    if !crate::flatpak_portal::valid_running_environment() {
        return StartupOutcome::Unknown;
    }
    let Ok(Ok(connection)) = tokio::time::timeout(LOOKUP_TIMEOUT, Connection::session()).await
    else {
        return StartupOutcome::Unknown;
    };
    let Ok(Some(owner)) = tokio::time::timeout(LOOKUP_TIMEOUT, portal_owner(&connection)).await
    else {
        return StartupOutcome::Unknown;
    };
    let Some(sender) = connection.unique_name() else {
        return StartupOutcome::Unknown;
    };
    // Each request uses a fresh D-Bus connection, so the unique sender
    // disambiguates even a wrapped process-local sequence.
    let sequence = REQUEST_SEQUENCE.fetch_add(1, Ordering::Relaxed);
    let token = format!("cfvigil_{sequence}");
    let Some(expected) = request_path(sender.as_str(), &token) else {
        return StartupOutcome::Unknown;
    };
    match tokio::time::timeout(
        RESPONSE_TIMEOUT,
        request_response(&connection, owner.as_str(), &expected, &token, enabled),
    )
    .await
    {
        Ok(Some(outcome)) => outcome,
        _ => {
            close_own_request(&connection, owner.as_str(), &expected).await;
            StartupOutcome::Unknown
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_sender_and_handle_are_bounded_request_elements() {
        assert_eq!(
            request_path(":1.23", "cfvigil_4").as_deref(),
            Some("/org/freedesktop/portal/desktop/request/1_23/cfvigil_4")
        );
        for (sender, token) in [
            ("org.freedesktop.portal.Desktop", "cfvigil_4"),
            (":", "cfvigil_4"),
            (":1/23", "cfvigil_4"),
            (":1.23", ""),
            (":1.23", "../other"),
            (":1.23", "some-other"),
        ] {
            assert_eq!(request_path(sender, token), None);
        }
    }

    #[test]
    fn only_exact_success_confirms_the_requested_startup_action() {
        for requested in [false, true] {
            for code in [0, 1, 2, u32::MAX] {
                for background in [None, Some(false), Some(true)] {
                    for autostart in [None, Some(false), Some(true)] {
                        let expected = if code == 1 {
                            StartupOutcome::NotApproved
                        } else if code != 0 || background.is_none() || autostart.is_none() {
                            StartupOutcome::Unknown
                        } else if autostart != Some(requested)
                            || (requested && background != Some(true))
                        {
                            StartupOutcome::NotApproved
                        } else {
                            StartupOutcome::Granted
                        };
                        assert_eq!(response_outcome(requested, code, background, autostart), expected,
                            "requested={requested}, code={code}, background={background:?}, autostart={autostart:?}");
                    }
                }
            }
        }
    }

    #[test]
    fn response_from_another_sender_or_request_cannot_confirm_startup() {
        let owner = ":1.42";
        let path = "/org/freedesktop/portal/desktop/request/1_17/cfvigil_1";
        for (sender, actual_path, interface, member, expected) in [
            (
                owner,
                path,
                REQUEST,
                "Response",
                Some(StartupOutcome::Granted),
            ),
            (":1.43", path, REQUEST, "Response", None),
            (
                owner,
                "/org/freedesktop/portal/desktop/request/1_17/cfvigil_2",
                REQUEST,
                "Response",
                None,
            ),
            (owner, path, BACKGROUND, "Response", None),
            (owner, path, REQUEST, "Other", None),
        ] {
            let response = Message::signal(actual_path, interface, member)
                .unwrap()
                .sender(sender)
                .unwrap()
                .build(&(
                    0u32,
                    HashMap::from([
                        ("background", Value::from(true)),
                        ("autostart", Value::from(true)),
                    ]),
                ))
                .unwrap();
            assert_eq!(decode_response(&response, owner, path, true), expected);
        }
        let malformed = Message::signal(path, REQUEST, "Response")
            .unwrap()
            .sender(owner)
            .unwrap()
            .build(&(
                0u32,
                HashMap::from([
                    ("background", Value::from(true)),
                    ("autostart", Value::from("yes")),
                ]),
            ))
            .unwrap();
        assert_eq!(
            decode_response(&malformed, owner, path, true),
            Some(StartupOutcome::Unknown)
        );
        let wrong_signature = Message::signal(path, REQUEST, "Response")
            .unwrap()
            .sender(owner)
            .unwrap()
            .build(&true)
            .unwrap();
        assert_eq!(decode_response(&wrong_signature, owner, path, true), None);
    }

    // Real D-Bus transport against an isolated, synthetic service. There are
    // deliberately no service-activation directories in this private bus;
    // tests cannot launch or contact the user's desktop portal or keyring.
    struct PrivateBus {
        process: Option<std::process::Child>,
        directory: std::path::PathBuf,
    }

    impl Drop for PrivateBus {
        fn drop(&mut self) {
            if let Some(process) = self.process.as_mut() {
                let _ = process.kill();
                let _ = process.wait();
            }
            let _ = std::fs::remove_dir_all(&self.directory);
        }
    }

    fn private_bus() -> (PrivateBus, String) {
        use std::{
            io::BufRead,
            process::{Command, Stdio},
        };
        let output = Command::new("mktemp")
            .args(["-d", "/tmp/cfvigil-portal.XXXXXX"])
            .output()
            .expect("create private bus directory");
        assert!(output.status.success());
        let directory = std::path::PathBuf::from(String::from_utf8(output.stdout).unwrap().trim());
        let mut bus = PrivateBus {
            process: None,
            directory,
        };
        let config = bus.directory.join("bus.conf");
        let contents = format!(
            r#"<busconfig><type>session</type><listen>unix:path={}</listen>
<auth>EXTERNAL</auth><policy context="default"><allow send_destination="*"/><allow receive_sender="*"/><allow own="*"/></policy></busconfig>"#,
            bus.directory.join("bus").display()
        );
        std::fs::write(&config, contents).unwrap();
        let process = Command::new("dbus-daemon")
            .arg("--nofork")
            .arg("--print-address=1")
            .arg("--config-file")
            .arg(&config)
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn();
        bus.process = Some(process.expect("start isolated bus"));
        let stdout = bus.process.as_mut().unwrap().stdout.take().unwrap();
        let (sender, receiver) = std::sync::mpsc::channel();
        let reader = std::thread::spawn(move || {
            let mut line = String::new();
            let result = std::io::BufReader::new(stdout)
                .read_line(&mut line)
                .map(|_| line);
            let _ = sender.send(result);
        });
        let address = receiver
            .recv_timeout(Duration::from_secs(5))
            .unwrap()
            .unwrap();
        reader.join().unwrap();
        assert!(address.starts_with("unix:path="));
        (bus, address.trim().to_owned())
    }

    #[derive(Clone)]
    struct SyntheticPortal {
        response: std::sync::Arc<std::sync::atomic::AtomicU32>,
        calls: std::sync::Arc<std::sync::atomic::AtomicU32>,
    }

    #[zbus::interface(name = "org.freedesktop.portal.Background")]
    impl SyntheticPortal {
        #[zbus(property, name = "version")]
        fn version(&self) -> u32 {
            2
        }

        async fn request_background(
            &self,
            parent: &str,
            mut options: HashMap<String, OwnedValue>,
            #[zbus(header)] header: zbus::message::Header<'_>,
            #[zbus(connection)] connection: &Connection,
        ) -> zbus::fdo::Result<OwnedObjectPath> {
            assert!(parent.is_empty());
            let sender = header.sender().unwrap();
            let token = String::try_from(options.remove("handle_token").unwrap()).unwrap();
            let enabled = bool::try_from(options.remove("autostart").unwrap()).unwrap();
            assert!(
                options.is_empty(),
                "the client must not submit an executable or host path"
            );
            let path = request_path(sender.as_str(), &token).unwrap();
            self.calls.fetch_add(1, Ordering::Relaxed);
            let code = self.response.load(Ordering::Relaxed);
            // Emit before returning the method reply: failure to subscribe
            // before dispatch must make this test fail, not create a retry.
            connection
                .emit_signal(
                    Some(sender.as_str()),
                    path.as_str(),
                    REQUEST,
                    "Response",
                    &(
                        code,
                        HashMap::from([
                            ("background", Value::from(true)),
                            ("autostart", Value::from(enabled)),
                        ]),
                    ),
                )
                .await
                .map_err(|_| zbus::fdo::Error::Failed("synthetic response failed".into()))?;
            Ok(OwnedObjectPath::try_from(path).unwrap())
        }
    }

    #[tokio::test]
    async fn private_bus_captures_early_response_and_refuses_missing_or_denied_portal() {
        use std::sync::{atomic::AtomicU32, Arc};
        let (_bus, address) = private_bus();
        tokio::time::timeout(Duration::from_secs(10), async {
            let client = zbus::connection::Builder::address(address.as_str())
                .unwrap()
                .build()
                .await
                .unwrap();
            assert!(portal_owner(&client).await.is_none());
            let response = Arc::new(AtomicU32::new(0));
            let calls = Arc::new(AtomicU32::new(0));
            let _service = zbus::connection::Builder::address(address.as_str())
                .unwrap()
                .name(PORTAL)
                .unwrap()
                .serve_at(
                    DESKTOP,
                    SyntheticPortal {
                        response: response.clone(),
                        calls: calls.clone(),
                    },
                )
                .unwrap()
                .build()
                .await
                .unwrap();
            let owner = portal_owner(&client).await.unwrap();
            let sender = client.unique_name().unwrap().as_str();
            for (token, enabled, code, expected) in [
                ("cfvigil_enable", true, 0, StartupOutcome::Granted),
                ("cfvigil_disable", false, 0, StartupOutcome::Granted),
                ("cfvigil_deny", true, 1, StartupOutcome::NotApproved),
                ("cfvigil_failed", false, 2, StartupOutcome::Unknown),
            ] {
                response.store(code, Ordering::Relaxed);
                let expected_path = request_path(sender, token).unwrap();
                assert_eq!(
                    request_response(&client, owner.as_str(), &expected_path, token, enabled).await,
                    Some(expected)
                );
            }
            assert_eq!(
                calls.load(Ordering::Relaxed),
                4,
                "exactly one method per explicit request"
            );
        })
        .await
        .expect("bounded isolated D-Bus exchange");
    }
}
