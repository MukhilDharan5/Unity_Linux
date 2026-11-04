use crate::{validate_command, validate_event, Plugin, Spec};
use anyhow::{bail, ensure, Result};
use serde_json::Value;

pub struct Feature;
impl Plugin for Feature {
    fn spec(&self) -> Spec {
        Spec { id: "sms", title: "Messages", group: "telephony", sensitive: true, blocked: "", actions: &["list", "send", "messages"] }
    }
    fn command(&self, action: &str, data: &Value) -> Result<()> {
        if action == "messages" { validate_messages(data) } else { validate_command(self.spec(), action, data) }
    }
    fn event(&self, data: &Value) -> Result<()> {
        validate_event("sms", data)?;
        if data.get("source").is_some() {
            ensure!(data["source"] == "unity_messages", "unrecognized SMS source");
            ensure!(["connected", "unavailable"].contains(&data["integration_state"].as_str().unwrap_or("")), "invalid integration state");
            ensure!(data["messages_state"].is_object(), "invalid Messages snapshot");
            if let Some(event) = data.get("messages_event") {
                ensure!(event["version"] == 1 && event["sequence"].is_u64(), "invalid Messages event");
                crate::text(event, "epoch", 64)?;
                crate::text(event, "event", 64)?;
                ensure!(event["data"].is_object(), "invalid Messages event data");
            }
        }
        Ok(())
    }
}

fn number(value: &Value, key: &str, min: u64, max: u64) -> Result<()> {
    ensure!(value[key].as_u64().is_some_and(|n| (min..=max).contains(&n)), "invalid {key}");
    Ok(())
}

pub fn validate_messages(value: &Value) -> Result<()> {
    ensure!(value.is_object() && serde_json::to_vec(value)?.len() <= 12000, "Messages request too large");
    let method = crate::text(value, "method", 32)?;
    let args = value.get("args").and_then(Value::as_object).ok_or_else(|| anyhow::anyhow!("missing Messages arguments"))?;
    ensure!(value.as_object().unwrap().keys().all(|k| k == "method" || k == "args"), "unknown Messages envelope field");
    let keys: &[&str] = match method {
        "getState" | "listSubscriptions" => &[],
        "listConversations" => &["limit", "cursor", "archived", "query"],
        "listMessages" => &["threadId", "limit", "cursor"],
        "searchMessages" => &["query", "limit", "cursor", "archived"],
        "searchContacts" => &["query", "limit"],
        "sendSms" => &["address", "body", "nonce", "subscriptionId", "draftVersion"],
        "markRead" | "deleteConversation" => &["threadId"],
        "setConversation" => &["threadId", "pinned", "archived", "muted"],
        "getDraft" | "resolveConversation" => &["address"],
        "setDraft" => &["address", "body", "expectedVersion"],
        _ => bail!("unsupported Messages method"),
    };
    ensure!(args.keys().all(|k| keys.contains(&k.as_str())), "unknown Messages argument");
    let a = &value["args"];
    if ["listMessages", "markRead", "deleteConversation", "setConversation"].contains(&method) {
        let id = crate::text(a, "threadId", 19)?;
        ensure!(id.bytes().all(|c| c.is_ascii_digit()) && id.parse::<i64>().is_ok_and(|n| n > 0), "invalid conversation ID");
    }
    if ["sendSms", "getDraft", "setDraft", "resolveConversation"].contains(&method) {
        crate::call_control::number(crate::text(a, "address", 64)?)?;
    }
    if let Some(cursor) = a.get("cursor") {
        number(cursor, "date", 0, 32_503_680_000_000)?;
        number(cursor, "id", 1, i64::MAX as u64)?;
    }
    if a.get("limit").is_some() { number(a, "limit", 1, 100)?; }
    for key in ["archived", "pinned", "muted"] {
        if a.get(key).is_some() { ensure!(a[key].is_boolean(), "invalid {key}"); }
    }
    if ["searchMessages", "searchContacts"].contains(&method) {
        let query = crate::text(a, "query", 512)?;
        ensure!(query.chars().count() <= 128 && (method != "searchMessages" || !query.is_empty()), "invalid query");
    }
    if ["sendSms", "setDraft"].contains(&method) {
        let body = crate::text(a, "body", 4096)?;
        ensure!(method != "sendSms" || !body.trim().is_empty(), "empty message");
    }
    if method == "sendSms" {
        ensure!(unity_protocol::valid_id(crate::text(a, "nonce", 32)?), "invalid send nonce");
        if a.get("subscriptionId").is_some() { number(a, "subscriptionId", 0, i32::MAX as u64)?; }
        if a.get("draftVersion").is_some() { number(a, "draftVersion", 0, i64::MAX as u64)?; }
    }
    if method == "setDraft" { number(a, "expectedVersion", 0, i64::MAX as u64)?; }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn rejects_unknown_commands_and_invalid_mutations() {
        for value in [json!({"method":"placeCall","args":{}}), json!({"method":"markRead","args":{"threadId":"-1"}}), json!({"method":"setDraft","args":{"address":"+123","body":"x","expectedVersion":-1}}), json!({"method":"sendSms","args":{"address":"+123","body":"hi","nonce":"bad"}})] {
            assert!(validate_messages(&value).is_err());
        }
        assert!(validate_messages(&json!({"method":"sendSms","args":{"address":"+123","body":"hi","nonce":"ab".repeat(16)}})).is_ok());
        assert!(validate_messages(&json!({"method":"listMessages","args":{"threadId":"42","cursor":{"date":1,"id":2},"limit":60}})).is_ok());
    }
}
