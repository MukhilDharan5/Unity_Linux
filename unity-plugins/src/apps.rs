use crate::{validate_command, Plugin, Spec};
use anyhow::{bail, Result};
use serde_json::Value;

pub fn valid_package(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 255
        && value.split('.').all(|part| {
            part.as_bytes().first().is_some_and(u8::is_ascii_alphabetic)
                && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        })
}

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "apps",
            title: "Phone apps",
            group: "remote",
            sensitive: true,
            blocked: "",
            actions: &["list", "icon"],
        }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        let fields = data.as_object().unwrap();
        if action == "icon" {
            if fields.len() != 1 || !data["package"].as_str().is_some_and(valid_package) {
                bail!("App icons require a valid package")
            }
        } else if !fields.is_empty() {
            bail!("App listing takes no options")
        }
        Ok(())
    }
    fn event(&self, _: &Value) -> Result<()> {
        bail!("Apps are listed only on request")
    }
}
