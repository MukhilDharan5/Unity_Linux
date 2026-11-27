use crate::{text, validate_command, Plugin, Spec};
use anyhow::{bail, ensure, Result};
use serde_json::Value;

pub struct Feature;

impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "shell",
            title: "Custom shell scripts",
            group: "remote",
            sensitive: true,
            blocked: "",
            actions: &["run"],
        }
    }

    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        ensure!(
            data.as_object()
                .unwrap()
                .keys()
                .all(|key| { matches!(key.as_str(), "script" | "timeout" | "privilege") }),
            "Unknown shell parameter"
        );
        ensure!(
            !text(data, "script", 8192)?.trim().is_empty(),
            "Enter a shell script"
        );
        if let Some(seconds) = data.get("timeout") {
            ensure!(
                seconds.as_u64().is_some_and(|n| (1..=120).contains(&n)),
                "Choose a timeout from 1 to 120 seconds"
            );
        }
        if let Some(permission) = data.get("privilege") {
            ensure!(
                permission
                    .as_str()
                    .is_some_and(|p| matches!(p, "app" | "shizuku")),
                "Choose app or shizuku permissions"
            );
        }
        Ok(())
    }

    fn event(&self, _: &Value) -> Result<()> {
        bail!("Shell output is returned only to the command's owner")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn script_parameters_are_bounded_and_not_reinterpreted() {
        Feature
            .command(
                "run",
                &json!({"script":"printf '%s' \"$HOME\"\nid", "timeout":10, "privilege":"shizuku"}),
            )
            .unwrap();
        for data in [
            json!({"script":""}),
            json!({"script":"x".repeat(8193)}),
            json!({"script":"id", "timeout":121}),
            json!({"script":"id", "privilege":"root"}),
            json!({"script":"id", "request_id":"a".repeat(32)}),
        ] {
            assert!(Feature.command("run", &data).is_err());
        }
    }
}
