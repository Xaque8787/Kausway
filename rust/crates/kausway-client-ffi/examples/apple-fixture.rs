//! Development fixture encoder, never a distributed executable. Read/write secrets via pipes.
use base64::{Engine, engine::general_purpose::STANDARD};
use kausway_rendezvous::{Code, fit_packet};
use kausway_transport::invite::InviteLink;
use std::{io::Read, time::SystemTime};

#[derive(serde::Deserialize)]
struct Request {
    link: String,
    port: Option<u16>,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input)?;
    let request: Request = serde_json::from_str(&input)?;
    let mut invitation = InviteLink::decode(&request.link)?;
    let port = request
        .port
        .or_else(|| {
            invitation
                .addr
                .ip_addrs()
                .find(|a| a.is_ipv4())
                .map(|a| a.port())
        })
        .ok_or("host fixture has no IPv4 listener")?;
    // The simulator shares the Mac's loopback network. Avoid LAN privacy prompts and public DNS.
    invitation.addr = invitation.addr.id.into();
    invitation.addr = invitation.addr.with_ip_addr(([127, 0, 0, 1], port).into());
    let now = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs();
    let code = Code::generate();
    let packet = fit_packet(
        &code.secrets(),
        &invitation,
        now + 600,
        now * 1_000_000,
        now,
    )?;
    println!(
        "{}",
        serde_json::json!({
            "link": invitation.encode(), "short_code": code.expose(),
            "key": packet.public_key().to_z32(), "packet": STANDARD.encode(packet.to_relay_payload()),
        })
    );
    Ok(())
}
