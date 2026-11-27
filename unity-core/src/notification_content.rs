//! Parse phone alerts locally and resolve them to desktop launch targets.
use regex_automata::meta::Regex;
use serde_json::Value;
use std::{process::Stdio, sync::LazyLock, time::Duration};

const LABEL: &str = concat!(
    r"(?i:\b(?:otp|2fa(?:\s+code)?|passkey(?: (?:code|pin))?",
    r"|one[ -]time (?:password|passcode|code|pin)",
    r"|(?:verification|authentication|confirmation|security|login|log[ -]in|sign[ -]in",
    r"|two[ -](?:factor|step)|pairing|recovery|backup|whatsapp) (?:code|pin))\b)"
);
const CODE: &str = r#"[‘“'"«]?\b(?P<code>(?:[Gg]-[0-9]{6}|[0-9]{3}[- ][0-9]{3}|[A-Za-z0-9]{3,5}-[A-Za-z0-9]{3,5}|[A-Za-z0-9]{4,10}))\b"#;
static CODE_PATTERNS: LazyLock<[Regex; 2]> = LazyLock::new(|| {
    [
        format!(r"{LABEL}(?i:[ \t]*(?:is\b)?[ \t]*[:=–-]?\s*){CODE}"),
        format!(
            r#"{CODE}[’”'"»]?(?i:\s+is\s+(?:your|the)\s+(?:[\p{{L}}][\p{{L}}-]*[ \t]+){{0,3}}){LABEL}"#
        ),
    ]
    .map(|pattern| Regex::new(&pattern).expect("valid notification code pattern"))
});

pub(super) fn verification_code(title: &str, body: &str) -> Option<String> {
    let text = format!("{title}\n{body}");
    let mut found = None;
    for pattern in CODE_PATTERNS.iter() {
        for capture in pattern.captures_iter(&text) {
            let span = capture.get_group_by_name("code")?;
            let raw = &text[span.start..span.end];
            let number = raw
                .strip_prefix("G-")
                .or_else(|| raw.strip_prefix("g-"))
                .unwrap_or(raw);
            let digits = number.bytes().filter(u8::is_ascii_digit).count();
            if digits == 0
                || text[span.end..].starts_with(['-', '/', '@', '_'])
                || text[span.end..]
                    .strip_prefix('.')
                    .is_some_and(|suffix| suffix.starts_with(char::is_alphanumeric))
            {
                continue;
            }
            let code = if number
                .bytes()
                .all(|c| c.is_ascii_digit() || c == b'-' || c == b' ')
            {
                if !(4..=8).contains(&digits) {
                    continue;
                }
                number.replace(['-', ' '], "")
            } else {
                raw.to_owned()
            };
            if found.as_ref().is_some_and(|previous| previous != &code) {
                return None;
            }
            found = Some(code);
        }
    }
    found
}

#[derive(Clone)]
pub(super) struct App {
    package: String,
    name: String,
}

impl App {
    pub fn from_notification(value: &Value) -> Option<Self> {
        Self::new(
            value["app"].as_str()?,
            value["app_name"].as_str().unwrap_or_default(),
        )
    }

    pub fn new(package: &str, name: &str) -> Option<Self> {
        if !package.contains('.')
            || !package.split('.').all(|part| {
                !part.is_empty() && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
            })
        {
            return None;
        }
        let name = if name.len() <= 256 && !name.contains('\0') {
            name.trim()
        } else {
            ""
        };
        Some(Self {
            package: package.into(),
            name: name.into(),
        })
    }

    pub async fn open(&self, activation: &str) -> bool {
        self.resolve("open", activation).await
    }

    pub async fn available(&self) -> bool {
        self.resolve("check", "").await
    }

    async fn resolve(&self, action: &str, activation: &str) -> bool {
        let mut command = tokio::process::Command::new("python3");
        command
            .args([
                "-c",
                include_str!("notification_app.py"),
                action,
                &self.package,
                &self.name,
            ])
            .envs(crate::desktop::environment().await)
            .env_remove("XDG_ACTIVATION_TOKEN")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if !activation.is_empty() {
            command.env("XDG_ACTIVATION_TOKEN", activation);
        }
        matches!(
            tokio::time::timeout(Duration::from_secs(4), command.status()).await,
            Ok(Ok(status)) if status.success()
        )
    }
}

#[cfg(test)]
mod tests {
    use super::verification_code;

    #[test]
    fn recognizes_explicit_codes_in_the_title_and_body() {
        for (title, body, code) in [
            ("Bank", "OTP: 006821. Never share it.", "006821"),
            ("WhatsApp", "Your WhatsApp code is 123-456", "123456"),
            (
                "Google",
                "G-123456 is your Google verification code.",
                "123456",
            ),
            ("Sign-in code", "098765", "098765"),
            ("Passkey", "Passkey verification code: “AB23cD”", "AB23cD"),
            ("Bluetooth pairing", "Passkey: 056219", "056219"),
            ("2FA", "Code: 123 456", "123456"),
            ("Delivery", "1234 is your OTP for this delivery.", "1234"),
            (
                "Sign-in code: 001234",
                "Your verification code is 001234.",
                "001234",
            ),
            ("Account", "Backup code: AB9D-7P4K", "AB9D-7P4K"),
        ] {
            assert_eq!(
                verification_code(title, body).as_deref(),
                Some(code),
                "{body}"
            );
        }
    }

    #[test]
    fn skips_numbers_without_clear_code_context() {
        for (title, body) in [
            ("WhatsApp", "Call me at 123456."),
            ("Sale", "Use promo code SALE2026."),
            ("Account", "Your passkey is ready to use."),
            ("Bank", "Never share your OTP. Call us at 1-888-555-1234."),
            ("Bank", "Security code expires in 1234 minutes."),
            ("Bank", "OTP: 1234. Verification code: 5678."),
            ("Account", "Verification code: https://example.test/123456"),
            ("Account", "OTP: 123456.example.test"),
            ("Account", "OTP: 1122334455"),
        ] {
            assert_eq!(verification_code(title, body), None, "{body}");
        }
    }
}
