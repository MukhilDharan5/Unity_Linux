//! Durable, acknowledged connection metadata carried only by authenticated sessions.
use super::Engine;
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{net::IpAddr, path::Path};
use unity_protocol::Message;

pub(crate) const FEATURE: &str = "_connection";

#[derive(Default, Serialize, Deserialize)]
pub(crate) struct Metadata {
    revision: u64,
    snapshot: Value,
    // Keep the original pairing identity for existing biometric enrollments.
    identities: Vec<String>,
}

impl Metadata {
    pub fn load(dir: &Path) -> Result<Self> {
        let path = dir.join("connection-metadata.json");
        if !path.exists() {
            return Ok(Self::default());
        }
        ensure!(
            std::fs::metadata(&path)?.len() <= 32768,
            "Connection metadata is too large"
        );
        let value: Self = serde_json::from_slice(&std::fs::read(path)?)?;
        ensure!(
            value.revision <= i64::MAX as u64,
            "Invalid connection revision"
        );
        ensure!(
            value.identities.len() <= 32 && value.identities.iter().all(|p| fingerprint(p)),
            "Invalid identity history"
        );
        Ok(value)
    }

    fn update(&mut self, dir: &Path, mut snapshot: Value) -> Result<Value> {
        if self.snapshot != snapshot {
            let pin = snapshot["tls_fingerprint"]
                .as_str()
                .context("Missing TLS identity")?;
            let mut identities = self.identities.clone();
            if !identities.iter().any(|p| p == pin) {
                ensure!(identities.len() < 32, "TLS identity history is full");
                identities.push(pin.into());
            }
            let revision = self
                .revision
                .checked_add(1)
                .filter(|r| *r <= i64::MAX as u64)
                .context("Connection revision exhausted")?;
            let next = Self {
                revision,
                snapshot: snapshot.clone(),
                identities,
            };
            unity_security::write_private(
                &dir.join("connection-metadata.json"),
                &serde_json::to_vec(&next)?,
            )?;
            *self = next;
        }
        snapshot["kind"] = json!("snapshot");
        snapshot["revision"] = json!(self.revision);
        Ok(snapshot)
    }

    pub fn accepts_identity(&self, pin: &str) -> bool {
        self.identities.iter().any(|known| known == pin)
    }
}

fn fingerprint(pin: &str) -> bool {
    pin.len() == 64
        && pin
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub(crate) fn validate_phone_update(data: &Value) -> Result<()> {
    ensure!(
        data["version"] == 1 && data["origin"] == "phone" && data["kind"] == "network_changed",
        "Invalid phone connection update"
    );
    ensure!(
        data["update_id"]
            .as_str()
            .is_some_and(unity_protocol::valid_id),
        "Invalid phone update identifier"
    );
    let addresses = data["lan_addresses"]
        .as_array()
        .context("Missing phone addresses")?;
    ensure!(addresses.len() <= 16, "Too many phone addresses");
    for value in addresses {
        let ip: IpAddr = value.as_str().context("Invalid phone address")?.parse()?;
        ensure!(
            !ip.is_loopback() && !ip.is_unspecified() && !ip.is_multicast(),
            "Invalid phone address"
        );
    }
    Ok(())
}

impl Engine {
    pub fn identity(&self) -> unity_security::Identity {
        self.identity
            .read()
            .unwrap_or_else(|p| p.into_inner())
            .clone()
    }

    pub(crate) async fn connection_snapshot(&self) -> Result<Value> {
        let mut snapshot = self.network_info().await;
        snapshot["tls_fingerprint"] = json!(self.identity().fingerprint);
        let bluetooth = self.bluetooth_info().await;
        let mut addresses: Vec<_> = bluetooth["adapters"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|adapter| adapter["address"].as_str().map(str::to_owned))
            .take(8)
            .collect();
        addresses.sort();
        addresses.dedup();
        snapshot["bluetooth_addresses"] = json!(addresses);
        self.connection_metadata
            .lock()
            .await
            .update(&self.dir, snapshot)
    }

    /// Existing TLS sessions retain their keys while new sessions use the new certificate.
    /// Retried snapshots authorize the new pin through either surviving trusted link.
    pub(crate) fn refresh_identity(&self) {
        match unity_security::Identity::load(&self.dir) {
            Ok(identity) => {
                let mut current = self.identity.write().unwrap_or_else(|p| p.into_inner());
                if current.fingerprint != identity.fingerprint {
                    tracing::info!("TLS identity updated; notifying paired devices over their authenticated links");
                    *current = identity;
                }
            }
            Err(error) => {
                tracing::debug!(%error, "Keeping the current TLS identity; replacement is unavailable or invalid")
            }
        }
    }

    pub(crate) async fn receive_connection_update(
        &self,
        id: &str,
        generation: &str,
        data: Value,
    ) -> Result<()> {
        ensure!(
            serde_json::to_vec(&data)?.len() <= 16384,
            "Connection update is too large"
        );
        ensure!(data["version"] == 1, "Unsupported connection update");
        let snapshot = self.connection_snapshot().await?;
        let revision = snapshot["revision"]
            .as_u64()
            .context("Missing connection revision")?;
        let mut state = self.state.lock().await;
        let session = state
            .sessions
            .get_mut(id)
            .and_then(|links| links.0.iter_mut().find(|s| s.generation == generation))
            .context("Connection was replaced")?;
        ensure!(
            session.connection_info,
            "Connection updates were not negotiated"
        );
        match data["kind"].as_str() {
            Some("ack") => {
                let received = data["revision"]
                    .as_u64()
                    .context("Invalid connection acknowledgement")?;
                ensure!(
                    received > 0 && received <= revision,
                    "Invalid connection acknowledgement"
                );
                session.connection_revision = session.connection_revision.max(received);
            }
            Some("network_changed") => {
                validate_phone_update(&data)?;
                let mut snapshot = snapshot;
                snapshot["phone_update"] = data["update_id"].clone();
                session.peer_network = data;
                session
                    .recovery_tx
                    .try_send(Message::Event {
                        feature: FEATURE.into(),
                        data: snapshot,
                    })
                    .context("Connection update queue is full")?;
            }
            _ => bail!("Unknown connection update"),
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn revisions_survive_restarts_and_old_authentication_identities_survive_rotation() {
        let dir = std::env::temp_dir().join(format!("unity-connection-{}", uuid::Uuid::new_v4()));
        unity_security::private_dir(&dir).unwrap();
        let mut metadata = Metadata::load(&dir).unwrap();
        let first = json!({"tls_fingerprint":"ab".repeat(32),"lan_endpoints":[]});
        assert_eq!(metadata.update(&dir, first.clone()).unwrap()["revision"], 1);
        assert_eq!(metadata.update(&dir, first).unwrap()["revision"], 1);
        let mut metadata = Metadata::load(&dir).unwrap();
        let changed = json!({"tls_fingerprint":"cd".repeat(32),"lan_endpoints":[]});
        assert_eq!(metadata.update(&dir, changed).unwrap()["revision"], 2);
        assert!(metadata.accepts_identity(&"ab".repeat(32)));
        assert!(metadata.accepts_identity(&"cd".repeat(32)));
        assert!(!metadata.accepts_identity(&"ef".repeat(32)));
        std::fs::remove_dir_all(dir).unwrap();
    }
}
