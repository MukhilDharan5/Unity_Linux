//! Bounded usage snapshots and app-only combined display totals over the paired connection.
use crate::{text, Plugin, Spec};
use anyhow::{bail, ensure, Result};
use serde_json::Value;

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec {
            id: "wellbeing",
            title: "Screen time",
            group: "health",
            sensitive: true,
            blocked: "",
            actions: &["read", "page", "summary"],
        }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        let object = data
            .as_object()
            .ok_or_else(|| anyhow::anyhow!("Usage arguments must be an object"))?;
        ensure!(
            serde_json::to_vec(data)?.len() <= 1024,
            "Usage request too large"
        );
        match action {
            "read" => {
                ensure!(object.len() == 2, "Unknown usage argument");
                let start = data["start_ms"]
                    .as_u64()
                    .ok_or_else(|| anyhow::anyhow!("Invalid start"))?;
                let end = data["end_ms"]
                    .as_u64()
                    .ok_or_else(|| anyhow::anyhow!("Invalid end"))?;
                ensure!(
                    start > 0
                        && end > start
                        && end - start <= 26 * 3_600_000
                        && end < 32_503_680_000_000,
                    "Invalid usage range"
                );
            }
            "page" => {
                ensure!(object.len() == 2, "Unknown usage argument");
                ensure!(
                    unity_protocol::valid_id(text(data, "token", 32)?),
                    "Invalid usage token"
                );
                ensure!(
                    data["offset"].as_u64().is_some_and(|n| n < 30000),
                    "Invalid usage offset"
                );
            }
            "summary" => {
                let fields = [
                    "version", "day", "start_ms", "end_ms", "generated_at_ms",
                    "combined_ms", "desktop_ms", "phone_ms", "overlap_ms",
                ];
                ensure!(
                    object.len() == fields.len()
                        && object.keys().all(|key| fields.contains(&key.as_str())),
                    "Unknown summary argument"
                );
                ensure!(
                    data["version"].as_u64() == Some(1),
                    "Unsupported summary version"
                );
                let day = text(data, "day", 10)?.as_bytes();
                ensure!(
                    day.len() == 10 && day[4] == b'-' && day[7] == b'-'
                        && day.iter().enumerate().all(|(i, c)| i == 4 || i == 7 || c.is_ascii_digit()),
                    "Invalid summary day"
                );
                let integer = |key: &str| {
                    data[key].as_u64().ok_or_else(|| anyhow::anyhow!("Invalid summary {key}"))
                };
                let (start, end, generated) = (
                    integer("start_ms")?, integer("end_ms")?, integer("generated_at_ms")?,
                );
                ensure!(
                    start > 0 && end > start && end < 32_503_680_000_000
                        && end - start <= 26 * 3_600_000
                        && generated >= start && generated < 32_503_680_000_000,
                    "Invalid summary range"
                );
                let (combined, desktop, phone, overlap) = (
                    integer("combined_ms")?, integer("desktop_ms")?,
                    integer("phone_ms")?, integer("overlap_ms")?,
                );
                let maximum = end.min(generated) - start;
                ensure!(
                    [combined, desktop, phone, overlap].iter().all(|&n| n <= maximum),
                    "Invalid summary duration"
                );
                ensure!(
                    combined >= desktop.max(phone) && combined <= desktop + phone
                        && overlap == desktop + phone - combined,
                    "Inconsistent combined screen time"
                );
            }
            _ => bail!("Unsupported screen time action"),
        }
        Ok(())
    }
    fn event(&self, _: &Value) -> Result<()> {
        bail!("Usage data is available only through approved requests")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn combined_display_totals_are_bounded_and_consistent() {
        let summary = json!({"version":1,"day":"2026-11-27","start_ms":1000,"end_ms":86401000,
            "generated_at_ms":21000,"combined_ms":15000,"desktop_ms":10000,"phone_ms":10000,"overlap_ms":5000});
        assert!(Feature.command("summary", &summary).is_ok());
        for (key, value) in [
            ("combined_ms", json!(20001)), ("combined_ms", json!(9999)),
            ("overlap_ms", json!(0)), ("phone_ms", json!(-1)),
            ("phone_ms", json!(true)), ("phone_ms", json!("10000")),
            ("desktop_ms", json!(1.5)), ("version", json!(2)),
            ("day", json!("../file")), ("generated_at_ms", json!(1)),
            ("end_ms", json!(u64::MAX)), ("extra", json!(true)),
        ] {
            let mut invalid = summary.clone();
            invalid[key] = value;
            assert!(Feature.command("summary", &invalid).is_err(), "{key}");
        }
        let mut invalid = summary.clone();
        invalid.as_object_mut().unwrap().remove("phone_ms");
        assert!(Feature.command("summary", &invalid).is_err());
    }
    #[test]
    fn accepts_bounded_reads_and_rejects_writes_and_invalid_ranges() {
        assert!(Feature
            .command("read", &json!({"start_ms":1,"end_ms":86400001}))
            .is_ok());
        assert!(Feature
            .command("page", &json!({"token":"ab".repeat(16),"offset":0}))
            .is_ok());
        for (action, value) in [
            ("write", json!({})),
            ("read", json!({"start_ms":2,"end_ms":1})),
            ("read", json!({"start_ms":1,"end_ms":999999999})),
            ("read", json!({"start_ms":1.1,"end_ms":2})),
            ("read", json!({"start_ms":1,"end_ms":2,"extra":true})),
            ("page", json!({"token":"../file","offset":0})),
            ("page", json!({"token":"ab".repeat(16),"offset":-1})),
        ] {
            assert!(Feature.command(action, &value).is_err());
        }
        assert!(Feature.event(&json!({"records":[]})).is_err());
    }
}
