//! Offer the Samsung hotspot routine when NetworkManager reports internet loss.
use crate::{Device, Engine, State};
use anyhow::Result;
use futures_lite::StreamExt;
use serde_json::json;
use std::{collections::HashMap, sync::Arc, time::Duration};
use tokio::{
    sync::watch,
    time::{interval, sleep, timeout, Instant, MissedTickBehavior},
};
use unity_protocol::Availability;
use unity_transport::Kind;
use zbus::{
    names::OwnedUniqueName,
    proxy::{Builder, CacheProperties},
    zvariant::Value,
    Proxy,
};

const NM: &str = "org.freedesktop.NetworkManager";
const NM_PATH: &str = "/org/freedesktop/NetworkManager";
const NOTICES: &str = "org.freedesktop.Notifications";
const NOTICES_PATH: &str = "/org/freedesktop/Notifications";
const ROUTINE: &str = "samsung_routines";
const DBUS_TIMEOUT: Duration = Duration::from_secs(2);
const LOSS_DELAY: Duration = Duration::from_secs(2);
const RECHECK_INTERVAL: Duration = Duration::from_secs(15);
const RECHECK_TIMEOUT: Duration = Duration::from_secs(25);
const PROMPT_LIFETIME: Duration = Duration::from_secs(60);

#[derive(Clone, Copy, PartialEq)]
enum Internet {
    Full,
    Lost,
    Unknown,
}

async fn internet(network: &Proxy<'_>) -> Internet {
    match timeout(DBUS_TIMEOUT, network.get_property::<u32>("State")).await {
        Ok(Ok(70)) => Internet::Full,
        // Networking disabled, disconnected, local-only, or site-only.
        Ok(Ok(10 | 20 | 50 | 60)) => Internet::Lost,
        _ => Internet::Unknown,
    }
}

async fn recheck_internet(engine: &Engine, network: &Proxy<'_>) {
    loop {
        if paired_phone(engine, None).await.is_some() {
            let settings = timeout(DBUS_TIMEOUT, async {
                tokio::try_join!(
                    network.get_property::<u32>("State"),
                    network.get_property::<bool>("ConnectivityCheckEnabled"),
                )
            })
            .await;
            // A default route can stay up when the router loses internet. Ask
            // NetworkManager to refresh its cached status using its own probe.
            if matches!(settings, Ok(Ok((60 | 70, true)))) {
                let _ = timeout(
                    RECHECK_TIMEOUT,
                    network.call::<_, _, u32>("CheckConnectivity", &()),
                )
                .await;
            }
        }
        sleep(RECHECK_INTERVAL).await;
    }
}

struct Prompt {
    id: u32,
    device: String,
    owner: OwnedUniqueName,
    expires: Instant,
}

pub(super) async fn run(engine: Arc<Engine>, mut stop: watch::Receiver<bool>) -> Result<()> {
    let system = zbus::Connection::system().await?;
    let network = Builder::<Proxy<'_>>::new(&system)
        .destination(NM)?
        .path(NM_PATH)?
        .interface(NM)?
        .cache_properties(CacheProperties::No)
        .build()
        .await?;
    let mut network_changes = network.receive_signal("StateChanged").await?;
    let bus = zbus::Connection::session().await?;
    let notifications = Proxy::new(&bus, NOTICES, NOTICES_PATH, NOTICES).await?;
    let dbus = zbus::fdo::DBusProxy::new(&bus).await?;
    let mut actions = notifications.receive_all_signals().await?;
    let mut tick = interval(LOSS_DELAY);
    tick.set_missed_tick_behavior(MissedTickBehavior::Skip);
    let mut recheck = std::pin::pin!(recheck_internet(&engine, &network));
    let mut notified = false;
    let mut lost_at = None::<Instant>;
    let mut prompt = None::<Prompt>;

    loop {
        tokio::select! {
            _ = stop.changed() => break,
            _ = &mut recheck => break,
            _ = tick.tick() => {},
            changed = network_changes.next() => {
                if changed.is_none() { break; }
            }
            signal = actions.next() => {
                let Some(signal) = signal else { break };
                let Some(active) = prompt.as_ref() else { continue };
                let header = signal.header();
                if header.sender().is_none_or(|sender| sender.as_str() != active.owner.as_str()) {
                    continue;
                }
                match header.member().map(|member| member.as_str()) {
                    Some("NotificationClosed") => {
                        if let Ok((id, _)) = signal.body().deserialize::<(u32, u32)>() {
                            if id == active.id { prompt = None; }
                        }
                        continue;
                    }
                    Some("ActionInvoked") => {
                        let Ok((id, action)) = signal.body().deserialize::<(u32, String)>() else { continue };
                        if id != active.id || !matches!(action.as_str(), "turn-on" | "cancel") {
                            continue;
                        }
                        let active = prompt.take().unwrap();
                        if action == "turn-on" && active.expires > Instant::now()
                            && dbus.get_name_owner(NOTICES.try_into()?).await.ok().as_ref() == Some(&active.owner)
                            && internet(&network).await == Internet::Lost
                            && paired_phone(&engine, Some(&active.device)).await.is_some()
                        {
                            if let Err(error) = engine.execute_routed(
                                &active.device, ROUTINE, "hotspot_on", json!({}),
                                "hotspot-prompt", Some(Kind::Bluetooth),
                            ).await {
                                tracing::debug!(%error, "Could not send the Bluetooth hotspot request");
                            }
                        }
                        close(&bus, &active).await;
                    }
                    _ => continue,
                }
            }
        }

        let current = internet(&network).await;
        match current {
            Internet::Full => {
                notified = false;
                lost_at = None;
            }
            Internet::Lost if !notified => {
                lost_at.get_or_insert_with(Instant::now);
            }
            _ => lost_at = None,
        }
        if let Some(active) = prompt.as_ref() {
            if current == Internet::Full
                || active.expires <= Instant::now()
                || paired_phone(&engine, Some(&active.device)).await.is_none()
            {
                close(&bus, active).await;
                prompt = None;
            }
        }
        if !notified && lost_at.is_some_and(|at| at.elapsed() >= LOSS_DELAY) {
            let Some((device, name)) = paired_phone(&engine, None).await else {
                continue;
            };
            let Ok(owner) = dbus.get_name_owner(NOTICES.try_into()?).await else {
                continue;
            };
            let notice = Proxy::new(&bus, owner.as_str(), NOTICES_PATH, NOTICES).await?;
            let Ok(Ok(caps)) = timeout(
                DBUS_TIMEOUT,
                notice.call::<_, _, Vec<String>>("GetCapabilities", &()),
            )
            .await
            else {
                continue;
            };
            if !caps.iter().any(|cap| cap == "actions") {
                continue;
            }
            let title = "Laptop has no internet";
            let name = if caps.iter().any(|cap| cap == "body-markup") {
                name.replace('&', "&amp;")
                    .replace('<', "&lt;")
                    .replace('>', "&gt;")
            } else {
                name
            };
            let body = format!("Turn on the mobile hotspot on {name} over Bluetooth?");
            let buttons = vec!["turn-on", "Turn On Hotspot", "cancel", "Cancel"];
            let hints = HashMap::from([("desktop-entry", Value::from("org.unityconnect.Unity"))]);
            let args = (
                "Unity",
                0u32,
                "org.unityconnect.Unity",
                title,
                body,
                buttons,
                hints,
                PROMPT_LIFETIME.as_millis() as i32,
            );
            if let Ok(Ok(id)) =
                timeout(DBUS_TIMEOUT, notice.call::<_, _, u32>("Notify", &args)).await
            {
                prompt = Some(Prompt {
                    id,
                    device,
                    owner,
                    expires: Instant::now() + PROMPT_LIFETIME,
                });
                notified = true;
            }
        }
    }
    if let Some(active) = prompt.as_ref() {
        close(&bus, active).await;
    }
    Ok(())
}

async fn close(bus: &zbus::Connection, prompt: &Prompt) {
    if let Ok(notice) = Proxy::new(bus, prompt.owner.as_str(), NOTICES_PATH, NOTICES).await {
        let _ = timeout(
            DBUS_TIMEOUT,
            notice.call::<_, _, ()>("CloseNotification", &(prompt.id,)),
        )
        .await;
    }
}

async fn paired_phone(engine: &Engine, requested: Option<&str>) -> Option<(String, String)> {
    let state = engine.state.lock().await;
    let phone = match requested {
        Some(id) => state
            .devices
            .get(id)
            .filter(|phone| eligible(&state, phone)),
        None => state.devices.values().find(|phone| eligible(&state, phone)),
    }?;
    Some((phone.id.clone(), phone.name.clone()))
}

fn eligible(state: &State, phone: &Device) -> bool {
    phone.connected
        && phone
            .capabilities
            .iter()
            .any(|c| c.id == ROUTINE && c.status == Availability::Available)
        && !phone.disabled.iter().any(|feature| feature == ROUTINE)
        && !phone
            .state
            .get("phone_connectivity")
            .is_some_and(|v| v["hotspot_enabled"] == true)
        && state
            .sessions
            .get(&phone.id)
            .and_then(|links| links.link(Kind::Bluetooth))
            .is_some()
}
