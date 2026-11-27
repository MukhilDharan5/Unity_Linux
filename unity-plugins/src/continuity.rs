use crate::{text, Plugin, Spec};
use anyhow::{ensure, Result};
use serde_json::Value;

pub const ID: &str = "continuity";
pub struct Feature;

pub fn valid_desktop_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 256
        && id.bytes().next().is_some_and(|c| c.is_ascii_alphanumeric())
        && id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
}

pub fn valid_name(name: &str) -> bool {
    !name.trim().is_empty() && name.len() <= 256 && !name.chars().any(char::is_control)
}

impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: ID,
            title: "App continuity",
            group: "notifications",
            sensitive: true,
            blocked: "",
            actions: &[],
        }
    }

    fn command(&self, _: &str, _: &Value) -> Result<()> {
        anyhow::bail!("App continuity only sends suggestions")
    }

    fn event(&self, data: &Value) -> Result<()> {
        let package = text(data, "package", 256)?;
        ensure!(
            data.as_object().is_some_and(|object| object.len() == 3)
                && unity_protocol::valid_id(text(data, "id", 32)?)
                && valid_desktop_id(package)
                && package.contains('.')
                && package.split('.').all(|part| !part.is_empty())
                && !package.contains('-')
                && valid_name(text(data, "name", 256)?),
            "invalid app continuity suggestion"
        );
        Ok(())
    }
}
