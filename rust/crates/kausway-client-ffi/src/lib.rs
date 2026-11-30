//! Language bindings only. Pairing, storage, transport and proxy behavior belong to the engine.
use kausway_client::{Client as Engine, ClientConfig as EngineConfig};
use kausway_rendezvous::backend::NetworkConfig;
use kausway_transport::net::RelayChoice;
use std::{path::PathBuf, sync::Arc, time::Duration};

uniffi::setup_scaffolding!();

#[derive(Clone, Debug, uniffi::Enum)]
pub enum RelayConfig {
    Default,
    Disabled,
    Custom { url: String },
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct RendezvousConfig {
    pub dht: bool,
    pub gateways: Vec<String>,
    pub timeout_seconds: u32,
}

impl Default for RendezvousConfig {
    fn default() -> Self {
        Self {
            dht: true,
            gateways: vec![],
            timeout_seconds: 10,
        }
    }
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct ClientConfig {
    /// Absolute path to a dedicated, application-private directory. Never log its secret files.
    pub data_dir: String,
    pub device_name: String,
    pub relay: RelayConfig,
    pub rendezvous: RendezvousConfig,
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct ProxyOptions {
    /// Zero requests an available port. The bind address is always 127.0.0.1.
    pub port: u16,
    pub protect_url: bool,
}

impl Default for ProxyOptions {
    fn default() -> Self {
        Self {
            port: 0,
            protect_url: true,
        }
    }
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct ProxyConnection {
    /// Keep the entire URL, including its capability path. Do not log it.
    pub proxy_url: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, uniffi::Enum)]
pub enum PairingStage {
    Resolving,
    Connecting,
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct PairingResult {
    pub host_id: String,
    pub transport_policy: String,
}

#[derive(Clone, Debug, uniffi::Record)]
pub struct ConnectionStatus {
    pub state: String,
    pub authorization: String,
    pub path: String,
    pub rtt_ms: Option<f64>,
    pub transport_policy: Option<String>,
    pub policy_enforcement: Option<String>,
    pub proxy_url: Option<String>,
    pub last_error: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, uniffi::Enum)]
pub enum ErrorCode {
    InvalidInvitation,
    Cancelled,
    RendezvousNotFound,
    RendezvousTimeout,
    RendezvousExpired,
    RendezvousInvalidRecord,
    RendezvousUnavailable,
    AuthorizationDenied,
    NotPaired,
    Closed,
    Configuration,
    Storage,
    Transport,
}

#[derive(Debug, thiserror::Error, uniffi::Error)]
pub enum ClientError {
    #[error("{code:?}: {message}")]
    Failure {
        code: ErrorCode,
        message: String,
        server_code: Option<String>,
    },
}

impl From<kausway_client::Error> for ClientError {
    fn from(error: kausway_client::Error) -> Self {
        use ErrorCode::*;
        let code = match error.code() {
            "invalid_invitation" => InvalidInvitation,
            "cancelled" => Cancelled,
            "rendezvous_not_found" => RendezvousNotFound,
            "rendezvous_timeout" => RendezvousTimeout,
            "rendezvous_expired" => RendezvousExpired,
            "rendezvous_invalid_record" => RendezvousInvalidRecord,
            "rendezvous_unavailable" => RendezvousUnavailable,
            "authorization_denied" => AuthorizationDenied,
            "not_paired" => NotPaired,
            "closed" => Closed,
            "configuration" => Configuration,
            "storage" => Storage,
            _ => Transport,
        };
        let server_code = match &error {
            kausway_client::Error::Denied(code) => Some(code.clone()),
            _ => None,
        };
        Self::Failure {
            code,
            message: error.to_string(),
            server_code,
        }
    }
}

fn configuration(message: &str) -> ClientError {
    kausway_client::Error::Configuration(message.into()).into()
}

/// UniFFI's Tokio compatibility runtime drives async operations without a caller-owned runtime.
/// No lifecycle mutex is added here: cancellation/progress/network refresh must bypass pairing.
#[derive(uniffi::Object)]
pub struct Client {
    engine: Arc<Engine>,
    runtime: tokio::runtime::Handle,
}

#[uniffi::export(async_runtime = "tokio")]
impl Client {
    #[uniffi::constructor]
    pub async fn initialize(config: ClientConfig) -> Result<Arc<Self>, ClientError> {
        let path = PathBuf::from(config.data_dir);
        if !path.is_absolute() {
            return Err(configuration(
                "absolute application-private storage path required",
            ));
        }
        let relay = match config.relay {
            RelayConfig::Default => RelayChoice::Default,
            RelayConfig::Disabled => RelayChoice::Disabled,
            RelayConfig::Custom { url } => RelayChoice::Custom(
                url.parse()
                    .map_err(|_| configuration("invalid relay URL"))?,
            ),
        };
        let engine = Engine::new_with_rendezvous(
            EngineConfig {
                data_dir: path,
                name: config.device_name,
                relay,
            },
            NetworkConfig {
                dht: config.rendezvous.dht,
                gateways: config.rendezvous.gateways,
                timeout: Duration::from_secs(u64::from(config.rendezvous.timeout_seconds)),
                ..Default::default()
            },
        )
        .await?;
        Ok(Arc::new(Self {
            engine: Arc::new(engine),
            runtime: tokio::runtime::Handle::current(),
        }))
    }

    /// Accept the full invitation URL or K1 short code. Never log either input.
    pub async fn pair(&self, input: String) -> Result<PairingResult, ClientError> {
        let result = self.engine.pair(&input).await?;
        Ok(PairingResult {
            host_id: result.host_id,
            transport_policy: result.transport_policy,
        })
    }

    pub fn pairing_stage(&self) -> Option<PairingStage> {
        self.engine.pairing_stage().map(|stage| match stage {
            kausway_client::PairingStage::Resolving => PairingStage::Resolving,
            kausway_client::PairingStage::Connecting => PairingStage::Connecting,
        })
    }

    pub fn cancel_pairing(&self) {
        self.engine.cancel_pairing();
    }

    /// None preserves the embedded defaults: automatic port, capability-protected URL.
    pub async fn start_proxy(
        &self,
        options: Option<ProxyOptions>,
    ) -> Result<ProxyConnection, ClientError> {
        let options = options.unwrap_or_default();
        let connection = self
            .engine
            .start_proxy(([127, 0, 0, 1], options.port).into(), options.protect_url)
            .await?;
        Ok(ProxyConnection {
            proxy_url: connection.proxy_url,
        })
    }

    pub async fn stop_proxy(&self) -> Result<(), ClientError> {
        self.engine.stop_proxy().await.map_err(Into::into)
    }

    /// Full status can wait behind pairing. Poll pairing_stage() for progress during pairing.
    pub async fn status(&self) -> ConnectionStatus {
        let status = self.engine.status().await;
        ConnectionStatus {
            state: status.state,
            authorization: status.authorization,
            path: status.path,
            rtt_ms: status.rtt_ms,
            transport_policy: status.transport_policy,
            policy_enforcement: status.policy_enforcement,
            proxy_url: status.proxy_url,
            last_error: status.last_error,
        }
    }

    pub async fn notify_network_change(&self) -> Result<(), ClientError> {
        self.engine
            .notify_network_change()
            .await
            .map_err(Into::into)
    }

    pub async fn forget_pairing(&self) -> Result<(), ClientError> {
        self.engine.forget_pairing().await.map_err(Into::into)
    }

    /// Await explicitly to close sessions, stop the proxy and release the storage lock.
    pub async fn shutdown(&self) {
        self.engine.shutdown().await;
    }
}

impl Drop for Client {
    fn drop(&mut self) {
        // Best effort only; foreign GC cannot await cleanup. Explicit shutdown is the contract.
        let engine = self.engine.clone();
        self.runtime.spawn(async move {
            engine.shutdown().await;
        });
    }
}

#[uniffi::export]
pub fn client_version() -> String {
    env!("CARGO_PKG_VERSION").into()
}

#[uniffi::export]
pub fn default_client_config(data_dir: String) -> ClientConfig {
    ClientConfig {
        data_dir,
        device_name: "Kausway client".into(),
        relay: RelayConfig::Default,
        rendezvous: RendezvousConfig::default(),
    }
}
