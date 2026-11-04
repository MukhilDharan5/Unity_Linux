//! Unity activates the separate Phone client; call presentation belongs to Phone.
use crate::Engine;
use anyhow::Result;
use std::{
    collections::{HashMap, HashSet},
    sync::Arc,
    time::{Duration, Instant},
};
pub(super) async fn launch_client(options: &[&str]) {
    launch_client_with_activation(options, "").await;
}
pub(super) async fn launch_client_with_activation(options: &[&str], activation: &str) {
    // Only use the sibling installed launcher; it verifies and approves its GTK child.
    // Development/test daemons never launch the user's installed UI.
    let Ok(executable) = std::env::current_exe() else {
        return;
    };
    let Some(directory) = executable
        .parent()
        .filter(|p| p.file_name().is_some_and(|n| n == "unity"))
    else {
        return;
    };
    let mut command = tokio::process::Command::new(directory.join("unityctl"));
    if !activation.is_empty() && activation.len() <= 4096 {
        command.env("XDG_ACTIVATION_TOKEN", activation);
    }
    command.envs(crate::desktop::environment().await);
    match command.arg("launch-gtk").args(options).spawn() {
        Ok(mut child) => {
            tokio::spawn(async move {
                match child.wait().await {
                    Ok(status) if status.success() => (),
                    result => {
                        tracing::warn!(?result, "Unity client launcher stopped unsuccessfully")
                    }
                }
            });
        }
        Err(error) => tracing::warn!(%error, "Could not open Unity client"),
    }
}
pub(super) async fn run(
    engine: Arc<Engine>,
    mut stop: tokio::sync::watch::Receiver<bool>,
) -> Result<()> {
    let mut changes = engine.changed.subscribe();
    let mut seen: HashMap<(String, String), Instant> = HashMap::new();
    let mut refresh = tokio::time::interval(Duration::from_secs(5));
    loop {
        tokio::select! {
            _ = stop.changed() => break,
            value = changes.recv() => { if matches!(value, Err(tokio::sync::broadcast::error::RecvError::Closed)) { break; } },
            _ = refresh.tick() => {}
        }
        let mut live = HashSet::new();
        let mut eligible = HashSet::new();
        for device in engine.devices().await {
            if !device.connected
                || device.disabled.iter().any(|f| f == "call_control")
                || !device.capabilities.iter().any(|c| {
                    c.id == "call_control" && c.status == unity_protocol::Availability::Available
                })
            {
                continue;
            }
            let Some(state) = device.state.get("call_control") else {
                continue;
            };
            if state["source"] != "unity_phone" {
                continue;
            }
            eligible.insert(device.id.clone());
            if let Some(calls) = state["calls"].as_array() {
                for call in calls {
                    if let Some(id) = call["id"].as_str() {
                        live.insert((device.id.clone(), id.to_owned()));
                    }
                }
            }
        }
        let now = Instant::now();
        seen.retain(|(device, _), last| {
            eligible.contains(device) && now.duration_since(*last) < Duration::from_millis(2500)
        });
        let devices: HashSet<_> = live
            .iter()
            .filter(|key| !seen.contains_key(*key))
            .map(|(device, _)| device.clone())
            .collect();
        for device in devices {
            launch_client(&["--unity-phone", &device]).await;
        }
        for key in live {
            seen.insert(key, now);
        }
    }
    Ok(())
}
