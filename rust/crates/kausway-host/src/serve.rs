//! The long-running host: binds Iroh and serves devices until a signal or control API shutdown.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use iroh::{Endpoint, EndpointAddr, SecretKey};
use kausway_transport::host::{HostService, serve};
use kausway_transport::net::{EndpointOptions, RelayChoice, bind_endpoint};
use kausway_transport::policy::TransportPolicy;
use kausway_transport::protocol::ALPN;
use tokio_util::sync::CancellationToken;
use tracing::{debug, info, warn};

use crate::config::{ControlConfig, HostConfig};
use crate::control::{ControlContext, TOKEN_FILE, load_or_create_token, serve_control};
use crate::fsutil::write_private_atomic;
use crate::registry::StateRegistry;
use crate::state::HostState;

/// The running host's current Iroh address, so `invite` can build links with relay and direct addresses.
pub const ADDR_FILE: &str = "endpoint-addr.json";
const MAINTENANCE_INTERVAL: Duration = Duration::from_secs(2);
const ONLINE_WAIT: Duration = Duration::from_secs(20);

pub async fn run(
    config: HostConfig,
    secret_key: SecretKey,
    state: Arc<HostState>,
) -> Result<(), String> {
    let policy = state.policy();
    if policy == TransportPolicy::RelayOnly && config.relay == RelayChoice::Disabled {
        return Err("relay_only needs a relay; KAUSWAY_RELAY_URL=none disables relays".into());
    }
    let options = EndpointOptions {
        relay: Some(config.relay.clone()),
        relay_transport_only: policy == TransportPolicy::RelayOnly,
    };
    let endpoint = bind_endpoint(secret_key, vec![ALPN.to_vec()], options)
        .await
        .map_err(|error| format!("could not start the Iroh endpoint: {error}"))?;
    let websocket = state.websocket();
    info!(
        endpoint_id = %endpoint.id(),
        origin = %config.origin.display(),
        policy = policy.as_str(),
        enforcement = policy.enforcement(),
        relay = ?config.relay,
        websockets = websocket.enabled,
        websocket_origin = websocket.origin_header.as_str(),
        "host started"
    );
    if policy == TransportPolicy::RelayOnly {
        info!(
            "relay_only: IP transports are disabled on this endpoint, so Iroh can only use relay paths; changing away from relay_only requires a restart"
        );
    }

    let shutdown = CancellationToken::new();
    let mut background = tokio::task::JoinSet::new();
    let service = HostService::new(
        config.origin.clone(),
        Arc::new(StateRegistry::new(state.clone())),
    );
    if let Some(control) = &config.control {
        let mut context = ControlContext::new(
            state.clone(),
            service.sessions(),
            Box::new({
                let endpoint = endpoint.clone();
                move || endpoint.addr()
            }),
            config.origin.display(),
            config.relay.clone(),
            policy == TransportPolicy::RelayOnly,
            &load_or_create_token(&config.data_dir, control.token.as_deref())?,
        );
        context.configuration =
            config
                .config_path
                .clone()
                .map(|path| crate::configuration::Configuration {
                    path,
                    data_dir: config.data_dir.clone(),
                    startup: config.startup_settings.clone(),
                });
        let listener = control_listener(control, &config.data_dir).await?;
        background.spawn(serve_control(listener, Arc::new(context), shutdown.clone()));
    }
    if config.relay != RelayChoice::Disabled {
        background.spawn({
            let endpoint = endpoint.clone();
            let shutdown = shutdown.clone();
            async move {
                tokio::select! {
                    _ = shutdown.cancelled() => {}
                    _ = report_online(endpoint) => {}
                }
            }
        });
    }
    background.spawn(maintain(
        endpoint.clone(),
        state.clone(),
        config.data_dir.join(ADDR_FILE),
        shutdown.clone(),
    ));
    background.spawn(crate::rendezvous::run(
        state,
        endpoint.clone(),
        shutdown.clone(),
        config.rendezvous.clone(),
    ));
    background.spawn(stop_on_signal(shutdown.clone()));

    serve(endpoint, service, shutdown.clone()).await;
    shutdown.cancel();
    if tokio::time::timeout(Duration::from_secs(3), async {
        while background.join_next().await.is_some() {}
    })
    .await
    .is_err()
    {
        background.abort_all();
        while background.join_next().await.is_some() {}
    }
    info!("host stopped");
    Ok(())
}

async fn control_listener(
    control: &ControlConfig,
    data_dir: &Path,
) -> Result<tokio::net::TcpListener, String> {
    let listener = tokio::net::TcpListener::bind(control.listen)
        .await
        .map_err(|error| {
            format!(
                "could not listen for the control API on {}: {error}",
                control.listen
            )
        })?;
    let listen = listener.local_addr().map_err(|error| error.to_string())?;
    write_private_atomic(
        &data_dir.join("control-address.json"),
        &serde_json::to_vec(&serde_json::json!({"listen": listen})).map_err(|e| e.to_string())?,
    )
    .map_err(|e| format!("could not publish local control listener: {e}"))?;
    let token_source = if control.token.is_some() {
        "KAUSWAY_CONTROL_TOKEN".to_owned()
    } else {
        data_dir.join(TOKEN_FILE).display().to_string()
    };
    info!(listen = %listen, token = %token_source, "control API v1 listening");
    Ok(listener)
}

async fn report_online(endpoint: Endpoint) {
    match tokio::time::timeout(ONLINE_WAIT, endpoint.online()).await {
        Ok(_) => info!(addr = ?endpoint.addr(), "connected to relay"),
        Err(_) => warn!(
            "no relay connection after {}s; only direct connections will work until it succeeds",
            ONLINE_WAIT.as_secs()
        ),
    }
}

/// Reloads state written by admin commands and publishes the endpoint address for `invite`.
async fn maintain(
    endpoint: Endpoint,
    state: Arc<HostState>,
    addr_path: PathBuf,
    shutdown: CancellationToken,
) {
    let mut interval = tokio::time::interval(MAINTENANCE_INTERVAL);
    let mut published: Option<EndpointAddr> = None;
    loop {
        tokio::select! {
            _ = shutdown.cancelled() => return,
            _ = interval.tick() => {}
        }
        let reload_state = state.clone();
        match tokio::task::spawn_blocking(move || reload_state.reload()).await {
            Ok(Ok(())) => {}
            Ok(Err(error)) => {
                warn!(%error, "could not reload host state; keeping the last good copy")
            }
            Err(_) => warn!("state reload task failed"),
        }
        let addr = endpoint.addr();
        if published.as_ref() != Some(&addr) {
            let path = addr_path.clone();
            let next_addr = addr.clone();
            match tokio::task::spawn_blocking(move || publish_addr(&path, &next_addr)).await {
                Ok(Ok(())) => {
                    debug!(?addr, "published endpoint address");
                    published = Some(addr);
                }
                Ok(Err(error)) => warn!(%error, "could not write {}", addr_path.display()),
                Err(_) => warn!("endpoint address task failed"),
            }
        }
    }
}

fn publish_addr(path: &Path, addr: &EndpointAddr) -> std::io::Result<()> {
    let bytes = serde_json::to_vec_pretty(addr).map_err(std::io::Error::other)?;
    write_private_atomic(path, &bytes)
}

/// Reads the address last published by a running host, if it belongs to `secret_key`'s identity.
pub fn published_addr(data_dir: &Path, secret_key: &SecretKey) -> Option<EndpointAddr> {
    let bytes = std::fs::read(data_dir.join(ADDR_FILE)).ok()?;
    let addr: EndpointAddr = serde_json::from_slice(&bytes).ok()?;
    (addr.id == secret_key.public()).then_some(addr)
}

async fn stop_on_signal(shutdown: CancellationToken) {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{SignalKind, signal};
        match signal(SignalKind::terminate()) {
            Ok(mut terminate) => {
                tokio::select! {
                    _ = wait_for_ctrl_c() => {}
                    _ = terminate.recv() => {}
                    _ = shutdown.cancelled() => return,
                }
            }
            Err(error) => {
                warn!(%error, "cannot listen for SIGTERM; use Ctrl-C or the control API to stop the host");
                tokio::select! {
                    _ = wait_for_ctrl_c() => {}
                    _ = shutdown.cancelled() => return,
                }
            }
        }
    }
    #[cfg(not(unix))]
    tokio::select! {
        _ = wait_for_ctrl_c() => {}
        _ = shutdown.cancelled() => return,
    }
    info!("stop requested, closing sessions");
    shutdown.cancel();
}

async fn wait_for_ctrl_c() {
    if let Err(error) = tokio::signal::ctrl_c().await {
        // A Windows supervisor can start us without a console. Failed signal
        // registration is not a stop request; the authenticated API still works.
        warn!(%error, "Ctrl-C unavailable; use the control API to stop this host");
        std::future::pending::<()>().await;
    }
}
