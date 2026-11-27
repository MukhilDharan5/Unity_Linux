//! App handoff sends a one-shot offer over a live paired connection.
use crate::{notification_content::App, Engine};
use anyhow::{ensure, Result};
use futures_lite::StreamExt;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, VecDeque},
    sync::Arc,
    time::Duration,
};
use tokio::{
    sync::{mpsc, watch, Mutex},
    time::{interval, timeout, Instant},
};
use unity_plugins::continuity::{valid_desktop_id, valid_name, ID};
use unity_protocol::{Availability, Message};
use zbus::zvariant::Value as Variant;

const SERVICE: &str = "org.freedesktop.Notifications";
const PATH: &str = "/org/freedesktop/Notifications";
const LIFETIME: Duration = Duration::from_secs(60);
const DBUS_TIMEOUT: Duration = Duration::from_secs(2);

struct Offer {
    device: String,
    generation: String,
    id: String,
    app: App,
    name: String,
    until: Instant,
}

struct Popup {
    offer: Offer,
    id: u32,
    activation: String,
}

pub(super) struct Backend {
    tx: mpsc::Sender<Offer>,
    rx: Mutex<Option<mpsc::Receiver<Offer>>>,
}

impl Backend {
    pub fn new() -> Self {
        let (tx, rx) = mpsc::channel(16);
        Self {
            tx,
            rx: Mutex::new(Some(rx)),
        }
    }

    pub fn received(&self, device: &str, generation: &str, data: &Value) {
        let (Some(package), Some(name), Some(id)) = (
            data["package"].as_str(),
            data["name"].as_str(),
            data["id"].as_str(),
        ) else {
            return;
        };
        if let Some(app) = App::new(package, name) {
            self.tx
                .try_send(Offer {
                    device: device.into(),
                    generation: generation.into(),
                    id: id.into(),
                    app,
                    name: name.into(),
                    until: Instant::now() + LIFETIME,
                })
                .ok();
        }
    }

    pub async fn run(&self, engine: Arc<Engine>, mut stop: watch::Receiver<bool>) -> Result<()> {
        let Some(mut rx) = self.rx.lock().await.take() else {
            return Ok(());
        };
        let bus = zbus::Connection::session().await?;
        let proxy = zbus::Proxy::new(&bus, SERVICE, PATH, SERVICE).await?;
        let dbus = zbus::fdo::DBusProxy::new(&bus).await?;
        let mut signals = proxy.receive_all_signals().await?;
        let mut changes = engine.changed.subscribe();
        let mut tick = interval(Duration::from_secs(1));
        let mut seen = VecDeque::new();
        let mut popups = HashMap::<String, Popup>::new();
        let mut owner = None;
        loop {
            tokio::select! {
                _ = stop.changed() => break,
                offer = rx.recv() => {
                    let Some(offer) = offer else { break };
                    let key = (offer.device.clone(), offer.id.clone());
                    if seen.contains(&key) || !offer.live(&engine, true).await {
                        continue;
                    }
                    if seen.len() == 128 { seen.pop_front(); }
                    seen.push_back(key);
                    if !offer.app.available().await { continue; }
                    let Ok(Ok(caps)) = timeout(DBUS_TIMEOUT, proxy.call::<_, _, Vec<String>>("GetCapabilities", &())).await
                        else { continue };
                    if !caps.iter().any(|cap| cap == "actions") || !offer.live(&engine, true).await {
                        continue;
                    }
                    let current = dbus.get_name_owner(SERVICE.try_into()?).await.ok();
                    if current != owner {
                        popups.clear();
                        owner = current;
                    }
                    if let Some(previous) = popups.remove(&offer.device) {
                        close(&bus, owner.as_ref(), previous.id).await;
                    }
                    let hints = HashMap::from([("desktop-entry", Variant::from("org.unityconnect.Unity"))]);
                    let actions = vec!["default", "Continue", "continue", "Continue", "cancel", "Cancel"];
                    let expiry = offer.until.saturating_duration_since(Instant::now()).as_millis().max(1) as i32;
                    // Use the unique owner so IDs never belong to a replacement notification server.
                    let Some(owner) = owner.as_ref() else { continue };
                    let notices = zbus::Proxy::new(&bus, owner.as_str(), PATH, SERVICE).await?;
                    let target = ("Unity", 0u32, "org.unityconnect.Unity",
                        format!("Continue {}?", offer.name), "From your phone", actions, hints, expiry);
                    if let Ok(Ok(id)) = timeout(DBUS_TIMEOUT, notices.call::<_, _, u32>("Notify", &target)).await {
                        popups.insert(offer.device.clone(), Popup { offer, id, activation: String::new() });
                    }
                }
                signal = signals.next() => {
                    let Some(signal) = signal else { break };
                    let header = signal.header();
                    if owner.is_none() || header.sender().map(|s| s.as_str()) != owner.as_ref().map(|s| s.as_str()) { continue; }
                    match header.member().map(|member| member.as_str()) {
                        Some("ActivationToken") => {
                            if let Ok((id, token)) = signal.body().deserialize::<(u32, String)>() {
                                if let Some(popup) = popups.values_mut().find(|p| p.id == id) {
                                    if token.len() <= 4096 && !token.contains('\0') { popup.activation = token; }
                                }
                            }
                        }
                        Some("NotificationClosed") => {
                            if let Ok((id, _)) = signal.body().deserialize::<(u32, u32)>() {
                                popups.retain(|_, p| p.id != id);
                            }
                        }
                        Some("ActionInvoked") => {
                            let Ok((id, action)) = signal.body().deserialize::<(u32, String)>() else { continue };
                            if !matches!(action.as_str(), "default" | "continue" | "cancel") { continue; }
                            if dbus.get_name_owner(SERVICE.try_into()?).await.ok() != owner {
                                popups.clear();
                                owner = None;
                                continue;
                            }
                            let device = popups.iter().find(|(_, p)| p.id == id).map(|(device, _)| device.clone());
                            if let Some(popup) = device.and_then(|device| popups.remove(&device)) {
                                close(&bus, owner.as_ref(), id).await;
                                if action != "cancel" && popup.offer.live(&engine, false).await {
                                    popup.offer.app.open(&popup.activation).await;
                                }
                            }
                        }
                        _ => (),
                    }
                }
                _ = changes.recv() => {},
                _ = tick.tick() => {},
            }
            let state = engine.state.lock().await;
            let mut closed = Vec::new();
            popups.retain(|device, p| {
                let keep = p.offer.until > Instant::now()
                    && state.devices.get(device).is_some_and(eligible);
                if !keep {
                    closed.push(p.id);
                }
                keep
            });
            drop(state);
            for id in closed {
                close(&bus, owner.as_ref(), id).await;
            }
        }
        for popup in popups.values() {
            close(&bus, owner.as_ref(), popup.id).await;
        }
        Ok(())
    }
}

async fn close(bus: &zbus::Connection, owner: Option<&zbus::names::OwnedUniqueName>, id: u32) {
    if let Some(owner) = owner {
        if let Ok(notices) = zbus::Proxy::new(bus, owner.as_str(), PATH, SERVICE).await {
            let _ = timeout(
                DBUS_TIMEOUT,
                notices.call::<_, _, ()>("CloseNotification", &(id,)),
            )
            .await;
        }
    }
}

fn eligible(device: &crate::Device) -> bool {
    device.connected
        && !device.disabled.iter().any(|feature| feature == ID)
        && device
            .capabilities
            .iter()
            .any(|cap| cap.id == ID && cap.status == Availability::Available)
}

impl Offer {
    async fn live(&self, engine: &Engine, exact_link: bool) -> bool {
        let state = engine.state.lock().await;
        self.until > Instant::now()
            && state.devices.get(&self.device).is_some_and(eligible)
            && (!exact_link
                || state
                    .sessions
                    .get(&self.device)
                    .and_then(|links| links.generation(&self.generation))
                    .is_some())
    }
}

impl Engine {
    pub async fn desktop_locked(&self, desktop_id: &str, name: &str) -> Result<()> {
        ensure!(
            valid_desktop_id(desktop_id) && valid_name(name),
            "invalid desktop app identity"
        );
        let (desktop_id, name) = if matches!(
            desktop_id,
            "firefox.desktop" | "org.mozilla.firefox.desktop"
        ) {
            match self
                .firefox
                .active_page()
                .await
                .as_deref()
                .and_then(web_identity)
            {
                Some(identity) => identity,
                None => (desktop_id, name),
            }
        } else {
            (desktop_id, name)
        };
        let data = json!({"id":uuid::Uuid::new_v4().simple().to_string(),"desktop_id":desktop_id,"name":name});
        let state = self.state.lock().await;
        for (id, device) in &state.devices {
            if eligible(device) {
                if let Some(link) = state
                    .sessions
                    .get(id)
                    .and_then(|s| s.select(unity_transport::Workload::Control))
                {
                    link.tx
                        .try_send(Message::Event {
                            feature: ID.into(),
                            data: data.clone(),
                        })
                        .ok();
                }
            }
        }
        Ok(())
    }
}

// Only service identity leaves the computer. Ignore URL paths, query strings and fragments.
fn web_identity(page: &str) -> Option<(&'static str, &'static str)> {
    let host = page
        .strip_prefix("https://")?
        .split(['/', '?', '#'])
        .next()?;
    Some(match host {
        "web.whatsapp.com" => ("com.whatsapp", "WhatsApp"),
        "music.youtube.com" => ("com.google.android.apps.youtube.music", "YouTube Music"),
        "www.youtube.com" | "youtube.com" => ("com.google.android.youtube", "YouTube"),
        "open.spotify.com" => ("com.spotify.music", "Spotify"),
        "web.telegram.org" => ("org.telegram.messenger", "Telegram"),
        "discord.com" => ("com.discord", "Discord"),
        "app.slack.com" => ("com.Slack", "Slack"),
        "teams.microsoft.com" => ("com.microsoft.teams", "Microsoft Teams"),
        "mail.google.com" => ("com.google.android.gm", "Gmail"),
        "drive.google.com" => ("com.google.android.apps.docs", "Google Drive"),
        "calendar.google.com" => ("com.google.android.calendar", "Google Calendar"),
        "photos.google.com" => ("com.google.android.apps.photos", "Google Photos"),
        "messages.google.com" => ("com.google.android.apps.messaging", "Google Messages"),
        "github.com" => ("com.github.android", "GitHub"),
        "www.instagram.com" | "instagram.com" => ("com.instagram.android", "Instagram"),
        "www.reddit.com" | "reddit.com" => ("com.reddit.frontpage", "Reddit"),
        "www.netflix.com" => ("com.netflix.mediaclient", "Netflix"),
        "www.notion.so" | "notion.so" => ("notion.id", "Notion"),
        "www.figma.com" => ("com.figma.mirror", "Figma"),
        "www.twitch.tv" => ("tv.twitch.android.app", "Twitch"),
        "x.com" => ("com.twitter.android", "X"),
        _ => return None,
    })
}
