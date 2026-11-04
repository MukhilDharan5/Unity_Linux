//! Bounded, explicit Unity Phone RPC transported by the existing call feature.
use anyhow::{bail, Result};
use serde_json::Value;
pub fn validate(data: &Value) -> Result<()> {
    let method = data["method"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("missing Phone method"))?;
    let args = data["args"]
        .as_object()
        .ok_or_else(|| anyhow::anyhow!("missing Phone arguments"))?;
    if data
        .as_object()
        .unwrap()
        .keys()
        .any(|k| k != "method" && k != "args")
        || serde_json::to_vec(data)?.len() > 240 * 1024 - 512
    {
        bail!("invalid Phone request")
    }
    let (required, optional): (&[&str], &[&str]) = match method {
        "getCallState"
        | "getActiveCalls"
        | "getAvailableAudioEndpoints"
        | "getCurrentAudioEndpoint"
        | "getSimAccounts"
        | "getPhoneSettings"
        | "openPhoneSettings" => (&[], &[]),
        "getContacts" | "getFavoriteContacts" => (&[], &["offset", "limit"]),
        "searchContacts" => (&["query"], &["offset", "limit"]),
        "getRecentCalls" => (&[], &["offset", "limit", "missed"]),
        "getContact" | "getContactDraft" | "getContactPhoto" | "exportContact"
        | "deleteContact" => (&["contactId"], &[]),
        "getCallPhoto" | "answerCall" | "rejectCall" | "endCall" | "holdCall" | "resumeCall"
        | "mergeCall" | "splitCall" | "swapCalls" | "stopDtmf" => (&["callId"], &[]),
        "sendDtmf" => (&["callId", "digit"], &[]),
        "selectCallAccount" => (&["callId", "simId"], &[]),
        "continuePostDial" => (&["callId", "proceed"], &[]),
        "setMuted" => (&["enabled"], &[]),
        "setAudioEndpoint" => (&["endpointId"], &[]),
        "placeCall" => (&["number"], &["simId"]),
        "setPhoneSettings" => (
            &[],
            &[
                "theme",
                "dynamic",
                "showNumbers",
                "defaultSim",
                "speedDials",
            ],
        ),
        "saveContact" => (
            &["fields"],
            &[
                "contactId",
                "first",
                "middle",
                "last",
                "display",
                "photoMode",
                "photo",
            ],
        ),
        "setContactFavorite" => (&["contactId", "starred"], &[]),
        "linkContacts" => (
            &[
                "contactId",
                "rawId",
                "otherContactId",
                "otherRawId",
                "together",
            ],
            &[],
        ),
        "getContactGroups" => (&["contactId", "rawId"], &[]),
        "setContactGroup" => (&["contactId", "rawId", "groupId", "enabled"], &[]),
        "createContactGroup" => (&["contactId", "rawId", "title"], &[]),
        "deleteRecentCall" => (&["recentId"], &[]),
        "clearRecentCalls" => (&["confirmed"], &[]),
        "editContactOnPhone" => (&[], &["contactId", "number"]),
        "composeSms" => (&["number"], &[]),
        _ => bail!("unsupported Unity Phone method"),
    };
    if required.iter().any(|k| !args.contains_key(*k))
        || args
            .keys()
            .any(|k| !required.contains(&k.as_str()) && !optional.contains(&k.as_str()))
    {
        bail!("invalid Phone arguments")
    }
    for (key, value) in args {
        match key.as_str() {
            "contactId" | "rawId" | "otherContactId" | "otherRawId" | "groupId" | "recentId" => {
                if !value.as_str().is_some_and(|s| {
                    !s.is_empty()
                        && s.len() <= 19
                        && s.bytes().all(|b| b.is_ascii_digit())
                        && s.parse::<i64>().is_ok_and(|i| i > 0)
                }) {
                    bail!("invalid provider ID")
                }
            }
            "callId" => {
                if !value.as_str().is_some_and(|s| {
                    !s.is_empty()
                        && s.len() <= 64
                        && s.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-')
                }) {
                    bail!("invalid Phone call ID")
                }
            }
            "number" => crate::call_control::number(
                value
                    .as_str()
                    .ok_or_else(|| anyhow::anyhow!("invalid number"))?,
            )?,
            "digit" => {
                if !value
                    .as_str()
                    .is_some_and(|s| s.len() == 1 && "0123456789*#ABCD".contains(s))
                {
                    bail!("invalid tone")
                }
            }
            "enabled" | "proceed" | "starred" | "together" | "missed" | "confirmed" | "dynamic"
            | "showNumbers" => {
                if !value.is_boolean() {
                    bail!("invalid boolean")
                }
            }
            "offset" | "limit" => {
                if !value.as_u64().is_some_and(|n| {
                    if key == "limit" {
                        (1..=100).contains(&n)
                    } else {
                        n <= 100000
                    }
                }) {
                    bail!("invalid page")
                }
            }
            "theme" => {
                if !value
                    .as_str()
                    .is_some_and(|s| ["system", "light", "dark"].contains(&s))
                {
                    bail!("invalid theme")
                }
            }
            "photoMode" => {
                if !value
                    .as_str()
                    .is_some_and(|s| ["keep", "replace", "remove"].contains(&s))
                {
                    bail!("invalid photo mode")
                }
            }
            "photo" => {
                if !value.as_str().is_some_and(|s| {
                    s.len() <= 132000
                        && s.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"+/=".contains(&b))
                }) {
                    bail!("invalid photo")
                }
            }
            "speedDials" => {
                let speed = value
                    .as_object()
                    .ok_or_else(|| anyhow::anyhow!("invalid speed dials"))?;
                for (key, number) in speed {
                    if !["2", "3", "4", "5", "6", "7", "8", "9"].contains(&key.as_str()) {
                        bail!("invalid speed key")
                    }
                    if !number.is_null() {
                        crate::call_control::number(
                            number
                                .as_str()
                                .ok_or_else(|| anyhow::anyhow!("invalid speed dial"))?,
                        )?;
                    }
                }
            }
            "fields" => {
                let fields = value
                    .as_array()
                    .ok_or_else(|| anyhow::anyhow!("invalid contact fields"))?;
                if fields.len() > 50 {
                    bail!("too many fields")
                }
                let mut size = 0;
                for field in fields {
                    let f = field
                        .as_object()
                        .ok_or_else(|| anyhow::anyhow!("invalid contact field"))?;
                    if f.keys()
                        .any(|k| !["mime", "value", "label", "extra", "type"].contains(&k.as_str()))
                    {
                        bail!("invalid field property")
                    }
                    for k in ["mime", "value", "label", "extra"] {
                        if let Some(v) = f.get(k) {
                            let s = v
                                .as_str()
                                .ok_or_else(|| anyhow::anyhow!("invalid contact field"))?;
                            if s.len() > 16384 {
                                bail!("contact field too long")
                            }
                            size += s.len();
                        } else if k == "mime" || k == "value" {
                            bail!("missing field")
                        }
                    }
                    if f.get("type")
                        .is_some_and(|v| !v.as_i64().is_some_and(|n| (0..=100).contains(&n)))
                    {
                        bail!("invalid field type")
                    }
                }
                if size > 70000 {
                    bail!("contact too large")
                }
            }
            _ => {
                if !value
                    .as_str()
                    .is_some_and(|s| s.len() <= 1024 && !s.chars().any(char::is_control))
                {
                    bail!("invalid Phone text")
                }
            }
        }
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn bounded_explicit_rpc() {
        for value in [
            json!({"method":"getFavoriteContacts","args":{"limit":50}}),
            json!({"method":"mergeCall","args":{"callId":"12345678-1234-1234-1234-123456789abc"}}),
            json!({"method":"saveContact","args":{"display":"Example","fields":[{"mime":"vnd.android.cursor.item/phone_v2","value":"123","type":0}]}}),
        ] {
            assert!(validate(&value).is_ok(), "{value}");
        }
        for value in [
            json!({"method":"shell","args":{}}),
            json!({"method":"getContact","args":{"contactId":"../1"}}),
            json!({"method":"clearRecentCalls","args":{}}),
            json!({"method":"setPhoneSettings","args":{"integration":true}}),
            json!({"method":"placeCall","args":{"number":"*123#"}}),
            json!({"method":"getContacts","args":{"limit":101}}),
            json!({"method":"deleteContact","args":{"contactId":"1","extra":true}}),
        ] {
            assert!(validate(&value).is_err(), "{value}");
        }
    }
}
