//! Phone sensors published as native laptop capture devices.
use crate::{validate_command, Plugin, Spec};
use anyhow::{ensure, Result};
use serde_json::Value;

pub struct Feature(pub &'static str);
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: self.0,
            title: if self.0 == "camera" {
                "Phone camera"
            } else {
                "Phone microphone"
            },
            group: "media",
            sensitive: true,
            blocked: "",
            actions: &["start", "stop"],
        }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        let data = data.as_object().unwrap();
        ensure!(
            data.is_empty()
                || self.0 == "camera"
                    && action == "start"
                    && data.len() == 1
                    && matches!(
                        data.get("facing").and_then(Value::as_str),
                        Some("front" | "back")
                    ),
            "Choose front or back camera; microphone and stop take no options"
        );
        Ok(())
    }
    fn event(&self, _: &Value) -> Result<()> {
        anyhow::bail!("Phone input state is owned by the laptop")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn sensor_commands_cannot_choose_programs_paths_or_capture_formats() {
        for kind in ["camera", "microphone"] {
            let feature = Feature(kind);
            feature.command("start", &json!({})).unwrap();
            feature.command("stop", &json!({})).unwrap();
            for payload in [
                json!({"device":"/dev/video0"}),
                json!({"rate":192000}),
                json!({"command":"capture"}),
            ] {
                assert!(feature.command("start", &payload).is_err());
            }
            assert!(feature.command("stop", &json!({"facing":"front"})).is_err());
        }
        Feature("camera")
            .command("start", &json!({"facing":"front"}))
            .unwrap();
        assert!(Feature("camera")
            .command("start", &json!({"facing":"external"}))
            .is_err());
        assert!(Feature("microphone")
            .command("start", &json!({"facing":"front"}))
            .is_err());
    }
}
