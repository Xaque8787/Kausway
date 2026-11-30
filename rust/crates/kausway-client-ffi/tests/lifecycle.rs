use kausway_client_ffi::{
    Client, ClientConfig, ClientError, ErrorCode, RelayConfig, default_client_config,
};
use std::{
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::Duration,
};

struct Directory(PathBuf);
impl Directory {
    fn new() -> Self {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        Self(std::env::temp_dir().join(format!(
            "kausway-ffi-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        )))
    }
    fn config(&self) -> ClientConfig {
        let mut config = default_client_config(self.0.to_str().unwrap().into());
        config.relay = RelayConfig::Disabled;
        config
    }
}
impl Drop for Directory {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn code(error: ClientError) -> ErrorCode {
    match error {
        ClientError::Failure { code, .. } => code,
    }
}

#[tokio::test]
async fn validates_configuration_and_preserves_engine_error_codes() {
    let directory = Directory::new();
    let mut config = directory.config();
    config.data_dir = "relative/path".into();
    assert_eq!(
        code(Client::initialize(config).await.err().unwrap()),
        ErrorCode::Configuration
    );
    let mut config = directory.config();
    config.rendezvous.timeout_seconds = 0;
    assert_eq!(
        code(Client::initialize(config).await.err().unwrap()),
        ErrorCode::Configuration
    );
    let mut config = directory.config();
    config.relay = RelayConfig::Custom {
        url: "invalid".into(),
    };
    assert_eq!(
        code(Client::initialize(config).await.err().unwrap()),
        ErrorCode::Configuration
    );
    assert!(
        !directory.0.exists(),
        "invalid configuration must not create storage"
    );
    let client = Client::initialize(directory.config()).await.unwrap();
    assert_eq!(
        code(client.pair("invalid".into()).await.unwrap_err()),
        ErrorCode::InvalidInvitation
    );
    assert_eq!(
        code(client.start_proxy(None).await.unwrap_err()),
        ErrorCode::NotPaired
    );
    client.shutdown().await;
    assert_eq!(
        code(client.notify_network_change().await.unwrap_err()),
        ErrorCode::Closed
    );
}

#[tokio::test]
async fn shutdown_releases_storage_without_forgetting_identity() {
    let directory = Directory::new();
    let client = Client::initialize(directory.config()).await.unwrap();
    assert_eq!(
        code(Client::initialize(directory.config()).await.err().unwrap()),
        ErrorCode::Storage
    );
    let identity = std::fs::read(directory.0.join("client.key")).unwrap();
    client.shutdown().await;
    client.shutdown().await;
    assert_eq!(client.status().await.state, "closed");
    let reopened = Client::initialize(directory.config()).await.unwrap();
    assert_eq!(
        identity,
        std::fs::read(directory.0.join("client.key")).unwrap()
    );
    reopened.forget_pairing().await.unwrap();
    assert_eq!(
        identity,
        std::fs::read(directory.0.join("client.key")).unwrap()
    );
    reopened.shutdown().await;
}

#[tokio::test]
async fn dropping_last_binding_owner_schedules_cleanup() {
    let directory = Directory::new();
    let client = Client::initialize(directory.config()).await.unwrap();
    drop(client);
    let reopened = tokio::time::timeout(Duration::from_secs(3), async {
        loop {
            if let Ok(client) = Client::initialize(directory.config()).await {
                break client;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("binding drop should release the engine storage lock");
    reopened.shutdown().await;
}

#[test]
fn preserves_authorization_and_discovery_details() {
    let error: ClientError = kausway_client::Error::Denied("pairing_token_invalid".into()).into();
    assert!(
        matches!(error, ClientError::Failure { code: ErrorCode::AuthorizationDenied, server_code: Some(code), .. } if code == "pairing_token_invalid")
    );
    use kausway_rendezvous::Error as R;
    for (error, expected) in [
        (R::NotFound, ErrorCode::RendezvousNotFound),
        (R::Timeout, ErrorCode::RendezvousTimeout),
        (R::Expired, ErrorCode::RendezvousExpired),
        (R::InvalidRecord, ErrorCode::RendezvousInvalidRecord),
        (R::TooLarge, ErrorCode::RendezvousInvalidRecord),
        (R::Network, ErrorCode::RendezvousUnavailable),
    ] {
        assert_eq!(
            code(kausway_client::Error::Rendezvous(error).into()),
            expected
        );
    }
}
