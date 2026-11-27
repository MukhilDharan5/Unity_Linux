use crate::{text, validate_command, Plugin, Spec};
use anyhow::{ensure, Context, Result};
use serde_json::Value;
use std::collections::HashSet;
use unity_protocol::valid_id;

pub const MAX_DEVICES: usize = 64;
pub const REVISION: u32 = 2;
pub const MODES: &[&str] = &["media", "calls", "media_calls", "off"];
pub const PROFILES: &[&str] = &["media", "calls", "le_audio"];

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "peripherals",
            title: "Connected devices",
            group: "connectivity",
            sensitive: true,
            blocked: "",
            actions: &[
                "refresh",
                "headset_settings",
                "bluetooth_connect",
                "bluetooth_disconnect",
                "bluetooth_scan",
                "headset_mode",
                "headset_profile",
            ],
        }
    }

    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        let fields = data.as_object().unwrap();
        let valid_device = data["id"].as_str().is_some_and(valid_id);
        let valid = match action {
            "refresh" | "bluetooth_scan" => fields.is_empty(),
            "headset_mode" => {
                valid_device
                    && fields.len() == 2
                    && data["mode"]
                        .as_str()
                        .is_some_and(|mode| MODES.contains(&mode))
            }
            "headset_profile" => {
                valid_device
                    && fields.len() == 3
                    && data["enabled"].is_boolean()
                    && data["profile"]
                        .as_str()
                        .is_some_and(|profile| PROFILES.contains(&profile))
            }
            _ => valid_device && fields.len() == 1,
        };
        ensure!(valid, "Invalid connected devices request");
        Ok(())
    }

    fn event(&self, data: &Value) -> Result<()> {
        let name = text(data, "name", 256)?;
        ensure!(
            !name.trim().is_empty() && !name.chars().any(char::is_control),
            "Invalid device name"
        );
        let devices = data["devices"]
            .as_array()
            .filter(|rows| rows.len() <= MAX_DEVICES)
            .context("Invalid peripheral list")?;
        let mut ids = HashSet::new();
        for device in devices {
            let id = text(device, "id", 32)?;
            let name = text(device, "name", 256)?;
            ensure!(
                valid_id(id)
                    && ids.insert(id)
                    && !name.trim().is_empty()
                    && !name.chars().any(char::is_control),
                "Invalid or duplicate peripheral"
            );
            ensure!(
                matches!(
                    text(device, "kind", 16)?,
                    "audio" | "mouse" | "keyboard" | "webcam" | "storage" | "bluetooth"
                ) && matches!(
                    text(device, "transport", 16)?,
                    "bluetooth" | "usb" | "wired" | "external"
                ),
                "Unknown peripheral type"
            );
            for flag in ["connected", "paired", "link_control"] {
                ensure!(
                    device.get(flag).is_none_or(Value::is_boolean),
                    "Invalid Bluetooth state"
                );
            }
            ensure!(
                device
                    .get("mode")
                    .is_none_or(|mode| mode.as_str().is_some_and(|v| MODES.contains(&v))),
                "Invalid headset mode"
            );
            ensure!(
                device
                    .get("modes")
                    .is_none_or(|modes| modes.as_array().is_some_and(|list| list.len()
                        <= MODES.len()
                        && list
                            .iter()
                            .all(|mode| mode.as_str().is_some_and(|v| MODES.contains(&v))))),
                "Invalid headset modes"
            );
            ensure!(
                device
                    .get("profiles")
                    .is_none_or(
                        |profiles| profiles.as_object().is_some_and(|map| map
                            .iter()
                            .all(|(key, value)| PROFILES.contains(&key.as_str())
                                && value.is_boolean()))
                    ),
                "Invalid headset profiles"
            );
        }
        for flag in ["control", "scan"] {
            ensure!(
                data.get(flag).is_none_or(Value::is_boolean),
                "Invalid peripheral permissions"
            );
        }
        Ok(())
    }
}
