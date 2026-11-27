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
        if action == "stop" {
            if fields.keys().any(|key| key != "session_id")
                || fields.contains_key("session_id")
                    && !data["session_id"]
                        .as_str()
                        .is_some_and(unity_protocol::valid_id)
            {
                bail!("Expected an optional session_id to close one app window")
            }
            return Ok(());
        }
        if fields.keys().any(|k| {
            action != "start"
                || !matches!(
                    k.as_str(),
                    "control" | "app" | "screen_off" | "desktop" | "resizable" | "desktop_mode"
                )
        }) || fields.contains_key("control") && !data["control"].is_boolean()
            || fields.contains_key("screen_off") && !data["screen_off"].is_boolean()
            || fields.contains_key("desktop") && !data["desktop"].is_boolean()
            || fields.contains_key("resizable") && !data["resizable"].is_boolean()
            || fields.contains_key("desktop_mode")
                && (data["desktop"] != true
                    || !data["desktop_mode"]
                        .as_str()
                        .is_some_and(|mode| matches!(mode, "android" | "samsung_dex")))
            || fields.contains_key("app")
                && !data["app"].as_str().is_some_and(crate::apps::valid_package)
            || data["desktop"] == true && fields.contains_key("app")
            || data["resizable"] == true && !fields.contains_key("app") && data["desktop"] != true
            || (fields.contains_key("app") || data["desktop"] == true || data["screen_off"] == true)
                && data["control"] == false
        {
            bail!("Expected boolean control/screen_off options and an app package; apps and screen-off require control")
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
            json!({"app":"+org.example.app"}),
            json!({"app":"org.example.app", "control":false}),
            json!({"app":"org.example.app", "screen_off":"true"}),
            json!({"app":"org.example.app;id"}),
            json!({"app":null}),
            json!({"screen_off":true,"control":false}),
            json!({"desktop":true,"app":"org.example.app"}),
            json!({"desktop":true,"control":false}),
            json!({"desktop":"true"}),
            json!({"desktop":true,"desktop_mode":"arbitrary"}),
            json!({"desktop_mode":"samsung_dex"}),
            json!({"resizable":true}),
            json!({"app":"org.example.app","resizable":"true"}),
        ] {
            assert!(Feature.command("start", &data).is_err());
        }
        assert!(Feature.command("stop", &json!({})).is_ok());
        assert!(Feature.command("stop", &json!({"control":false})).is_err());
        assert!(Feature.command("exec", &json!({})).is_err());
        assert!(Feature
            .command(
                "start",
                &json!({"desktop":true,"resizable":true,"screen_off":true})
            )
            .is_ok());
        assert!(Feature
            .command(
                "start",
                &json!({"desktop":true,"desktop_mode":"samsung_dex","resizable":true})
            )
            .is_ok());
    }
    #[test]
    fn virtual_apps_use_only_bounded_package_names() {
        assert!(Feature
            .command(
                "start",
                &json!({"control":true,"app":"org.example.App_2","screen_off":true})
            )
            .is_ok());
        assert!(Feature
            .command(
                "start",
                &json!({"app":"com.android.settings","screen_off":false})
            )
            .is_ok());
        for package in [
            "",
            "../app",
            "org..app",
            "org.1app",
            "?settings",
            "org.example$(id)",
        ] {
            assert!(!crate::apps::valid_package(package));
        }
        assert!(!crate::apps::valid_package(&"a".repeat(256)));
        assert!(crate::apps::Feature.command("list", &json!({})).is_ok());
        assert!(crate::apps::Feature
            .command("icon", &json!({"package":"org.example.app"}))
            .is_ok());
        assert!(crate::apps::Feature
            .command("icon", &json!({"package":"../icon.png"}))
            .is_err());
        assert!(crate::apps::Feature
            .command("list", &json!({"shell":"pm list packages"}))
            .is_err());
    }
}
