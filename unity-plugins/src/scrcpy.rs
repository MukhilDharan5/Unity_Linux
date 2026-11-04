use crate::{validate_command, Plugin, Spec};
use anyhow::{bail, Result};
use serde_json::Value;

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "scrcpy",
            title: "Phone screen and control (scrcpy)",
            group: "remote",
            sensitive: true,
            blocked: "",
            actions: &["start", "stop"],
        }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        let fields = data.as_object().unwrap();
        if fields.keys().any(|k| action != "start" || k != "control")
            || fields.contains_key("control") && !data["control"].is_boolean()
        {
            bail!("Expected an optional boolean control option")
        }
        Ok(())
    }
    fn event(&self, _: &Value) -> Result<()> {
        bail!("scrcpy uses authenticated stream sockets")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn accepts_only_start_control_or_empty_stop() {
        for data in [json!({}), json!({"control":true}), json!({"control":false})] {
            assert!(Feature.command("start", &data).is_ok());
        }
        for data in [
            json!({"control":"true"}),
            json!({"shell":"id"}),
            json!({"version":"other"}),
        ] {
            assert!(Feature.command("start", &data).is_err());
        }
        assert!(Feature.command("stop", &json!({})).is_ok());
        assert!(Feature.command("stop", &json!({"control":false})).is_err());
        assert!(Feature.command("exec", &json!({})).is_err());
    }
}
