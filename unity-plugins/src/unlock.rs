use crate::{validate_command, Plugin, Spec};
use anyhow::{bail, Result};
use serde_json::Value;

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "unlock",
            title: "Wake and unlock phone",
            group: "remote",
            sensitive: true,
            blocked: "",
            actions: &["unlock"],
        }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        validate_command(self.spec(), action, data)?;
        let fields = data.as_object().unwrap();
        if fields.keys().any(|k| k != "credential")
            || fields.contains_key("credential")
                && !data["credential"].as_str().is_some_and(|s| {
                    !s.is_empty() && s.len() <= 128 && s.bytes().all(|b| (32..=126).contains(&b))
                })
        {
            bail!("Expected an optional bounded unlock credential")
        }
        Ok(())
    }
    fn event(&self, _: &Value) -> Result<()> {
        bail!("unlock does not accept events")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn accepts_only_a_bounded_credential_and_never_shell_parameters() {
        assert!(Feature.command("unlock", &json!({})).is_ok());
        assert!(Feature
            .command("unlock", &json!({"credential":"1234"}))
            .is_ok());
        for data in [
            json!({"pin":"1234"}),
            json!({"shell":"id"}),
            json!([]),
            json!({"credential":""}),
            json!({"credential":"a".repeat(129)}),
            json!({"credential":"a\nb"}),
        ] {
            assert!(Feature.command("unlock", &data).is_err());
        }
        assert!(Feature.command("lock", &json!({})).is_err());
    }
}
