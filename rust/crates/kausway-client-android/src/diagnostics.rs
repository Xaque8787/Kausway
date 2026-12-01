//! Opt-in test diagnostics. Never format application data, span fields, URLs or raw errors.
use serde_json::{Map, Value, json};
use std::{
    fmt,
    net::{IpAddr, SocketAddr},
    sync::{
        OnceLock,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    time::{SystemTime, UNIX_EPOCH},
};
use tracing::{Event, Metadata, Subscriber, field::Visit, span};

static ENABLED: AtomicBool = AtomicBool::new(false);
static INITIALIZED: OnceLock<Result<(), ()>> = OnceLock::new();
static EVENTS: AtomicU64 = AtomicU64::new(0);
const EVENT_LIMIT: u64 = 10_000;

pub(super) fn enable() -> Result<(), ()> {
    *INITIALIZED.get_or_init(|| {
        tracing::subscriber::set_global_default(NetworkSubscriber::new(write_log))
            .map_err(|_| ())?;
        ENABLED.store(true, Ordering::Release);
        write_log(&json!({"event": "native_diagnostics_enabled"}).to_string());
        Ok(())
    })
}

pub(super) fn operation(operation: &str, outcome: &str) {
    if ENABLED.load(Ordering::Acquire)
        && matches!(
            operation,
            "initialize"
                | "pair"
                | "startProxy"
                | "stopProxy"
                | "networkChange"
                | "cancelPairing"
                | "forgetPairing"
                | "shutdown"
        )
    {
        write_log(
            &json!({"event": "native_operation", "operation": operation,
                         "outcome": outcome, "unix_ms": unix_ms()})
            .to_string(),
        );
    }
}

fn unix_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
}

struct NetworkSubscriber {
    next_span: AtomicU64,
    sink: Box<dyn Fn(&str) + Send + Sync>,
}
impl NetworkSubscriber {
    fn new(sink: impl Fn(&str) + Send + Sync + 'static) -> Self {
        Self {
            next_span: AtomicU64::new(1),
            sink: Box::new(sink),
        }
    }
}
impl Subscriber for NetworkSubscriber {
    fn enabled(&self, metadata: &Metadata<'_>) -> bool {
        ["iroh::", "netwatch::", "noq::", "noq_proto::", "noq_udp"]
            .iter()
            .any(|prefix| metadata.target().starts_with(prefix))
    }
    fn new_span(&self, _: &span::Attributes<'_>) -> span::Id {
        span::Id::from_u64(self.next_span.fetch_add(1, Ordering::Relaxed))
    }
    fn record(&self, _: &span::Id, _: &span::Record<'_>) {}
    fn record_follows_from(&self, _: &span::Id, _: &span::Id) {}
    fn enter(&self, _: &span::Id) {}
    fn exit(&self, _: &span::Id) {}
    fn event(&self, event: &Event<'_>) {
        let sequence = EVENTS.fetch_add(1, Ordering::Relaxed);
        if sequence >= EVENT_LIMIT {
            return;
        }
        let metadata = event.metadata();
        let mut fields = SafeFields::default();
        event.record(&mut fields);
        // Source location identifies the original event without persisting its raw
        // message. In particular QUIC stream buffers and parent span data stay private.
        (self.sink)(
            &json!({"event": "native_network", "sequence": sequence,
            "unix_ms": unix_ms(), "level": metadata.level().as_str(),
            "target": metadata.target(), "source_line": metadata.line(),
            "fields": fields.0})
            .to_string(),
        );
        if sequence + 1 == EVENT_LIMIT {
            (self.sink)(
                &json!({"event": "native_diagnostics_limit", "limit": EVENT_LIMIT}).to_string(),
            );
        }
    }
}

#[derive(Default)]
struct SafeFields(Map<String, Value>);
impl SafeFields {
    fn numeric(name: &str) -> bool {
        matches!(
            name,
            "is_major" | "len" | "count" | "port" | "open_paths" | "bytes" | "attempt"
        )
    }
    fn text(&mut self, name: &str, value: &str) {
        if matches!(
            name,
            "addr" | "local_addr" | "remote_addr" | "src" | "dst" | "bind_addr"
        ) {
            let value = value.trim_matches('"');
            let value = value
                .strip_prefix("Some(")
                .unwrap_or(value)
                .trim_end_matches(')');
            let value = value
                .strip_prefix("Ip(")
                .unwrap_or(value)
                .trim_end_matches(')');
            if let Ok(address) = value.parse::<SocketAddr>() {
                self.0.insert(name.into(), json!(address.to_string()));
            } else if let Ok(address) = value.parse::<IpAddr>() {
                self.0.insert(name.into(), json!(address.to_string()));
            }
        }
        if matches!(name, "message" | "error" | "err" | "cause" | "reason") {
            for marker in ["os error ", "Os { code: "] {
                if let Some((_, tail)) = value.split_once(marker) {
                    let digits: String = tail
                        .chars()
                        .take_while(char::is_ascii_digit)
                        .take(5)
                        .collect();
                    if let Ok(code) = digits.parse::<u16>() {
                        self.0.insert("os_error".into(), json!(code));
                    }
                }
            }
            let lower = value.to_lowercase();
            for (needle, category) in [
                ("rebind", "socket_rebind"),
                ("binding", "socket_bind"),
                ("successfully bound", "socket_bound"),
                ("link change", "link_change"),
                ("no default route", "no_default_route"),
                ("no changes detected", "network_unchanged"),
                ("external network activity", "network_refresh_received"),
                ("potential change", "network_refresh_check"),
                ("handshake", "handshake"),
                ("connecting", "connecting"),
                ("connected", "connected"),
                ("closed", "closed"),
                ("udp recv", "udp_receive"),
                ("udp send", "udp_send"),
                ("addrinuse", "address_in_use"),
                ("address already in use", "address_in_use"),
                ("permissiondenied", "permission_denied"),
                ("permission denied", "permission_denied"),
                ("operation not permitted", "permission_denied"),
                ("invalid argument", "invalid_argument"),
                ("invalidinput", "invalid_argument"),
                ("timed out", "timeout"),
                ("timedout", "timeout"),
                ("network is unreachable", "network_unreachable"),
                ("cannot assign requested address", "address_not_available"),
                ("no route to host", "no_route_to_host"),
                ("operation not supported", "not_supported"),
                ("connection refused", "connection_refused"),
                ("connection reset", "connection_reset"),
            ] {
                if lower.contains(needle) {
                    self.0.insert(category.into(), json!(true));
                }
            }
        }
    }
}
impl Visit for SafeFields {
    fn record_bool(&mut self, field: &tracing::field::Field, value: bool) {
        if Self::numeric(field.name()) {
            self.0.insert(field.name().into(), json!(value));
        }
    }
    fn record_u64(&mut self, field: &tracing::field::Field, value: u64) {
        if Self::numeric(field.name()) {
            self.0.insert(field.name().into(), json!(value));
        }
    }
    fn record_i64(&mut self, field: &tracing::field::Field, value: i64) {
        if Self::numeric(field.name()) {
            self.0.insert(field.name().into(), json!(value));
        }
    }
    fn record_str(&mut self, field: &tracing::field::Field, value: &str) {
        self.text(field.name(), value);
    }
    fn record_debug(&mut self, field: &tracing::field::Field, value: &dyn fmt::Debug) {
        if matches!(
            field.name(),
            "message"
                | "error"
                | "err"
                | "cause"
                | "reason"
                | "addr"
                | "local_addr"
                | "remote_addr"
                | "src"
                | "dst"
                | "bind_addr"
        ) {
            self.text(field.name(), &format!("{value:?}"));
        }
    }
}

fn write_log(line: &str) {
    #[cfg(target_os = "android")]
    {
        #[link(name = "log")]
        unsafe extern "C" {
            fn __android_log_write(
                priority: i32,
                tag: *const std::ffi::c_char,
                text: *const std::ffi::c_char,
            ) -> i32;
        }
        if let Ok(text) = std::ffi::CString::new(line) {
            // Both C strings remain alive for the duration of this synchronous call.
            unsafe {
                __android_log_write(4, c"KauswayNative".as_ptr(), text.as_ptr());
            }
        }
    }
    #[cfg(not(target_os = "android"))]
    eprintln!("KauswayNative: {line}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};

    #[test]
    fn captures_network_failure_without_messages_payloads_urls_or_span_fields() {
        let output = Arc::new(Mutex::new(Vec::<String>::new()));
        let captured = output.clone();
        let subscriber =
            NetworkSubscriber::new(move |line| captured.lock().unwrap().push(line.into()));
        tracing::subscriber::with_default(subscriber, || {
            let span =
                tracing::debug_span!(target: "iroh::socket", "fixture", token = "SPAN-SECRET");
            let _guard = span.enter();
            tracing::warn!(target: "iroh::socket", error = ?std::io::Error::new(std::io::ErrorKind::AddrInUse, "Address already in use"),
                payload = "TOKEN-SECRET", url = "http://127.0.0.1:1234/PROTECTED-SECRET/",
                addr = "127.0.0.1:9000", is_major = true,
                "failed to rebind transports kausway://invite/INVITE-SECRET");
            tracing::warn!(target: "kausway_transport", token = "OTHER-SECRET", "application event");
        });
        let lines = output.lock().unwrap();
        assert_eq!(lines.len(), 1);
        let record: Value = serde_json::from_str(&lines[0]).unwrap();
        assert_eq!(record["fields"]["address_in_use"], true);
        assert_eq!(record["fields"]["socket_rebind"], true);
        assert_eq!(record["fields"]["addr"], "127.0.0.1:9000");
        assert!(!lines[0].contains("SECRET"));
        assert!(!lines[0].contains("://"));
        assert!(!lines[0].contains("payload"));
    }

    #[test]
    fn retains_numeric_os_error_without_retaining_raw_error_text() {
        for message in [
            "Os { code: 98, kind: AddrInUse, message: SECRET }",
            "failed to rebind transports: SECRET (os error 98)",
        ] {
            let mut fields = SafeFields::default();
            fields.text("message", message);
            assert_eq!(fields.0["os_error"], 98);
            assert!(!serde_json::to_string(&fields.0).unwrap().contains("SECRET"));
        }
    }
}
