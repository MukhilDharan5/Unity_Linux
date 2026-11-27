//! Independent, session-bound camera and microphone streams to OS devices.
use super::{virtual_input, Engine, State};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::time::Duration;
use tokio::{
    io::AsyncReadExt,
    sync::{mpsc, oneshot, watch},
    time::timeout,
};
use unity_protocol::Message;
use unity_transport::{Kind, SecureStream, Workload};

pub(super) struct Session {
    device: String,
    generation: String,
    token: String,
    socket: Option<oneshot::Sender<SecureStream>>,
    pub operation: String,
    pub stop: watch::Sender<bool>,
    done: watch::Receiver<bool>,
    error: String,
}
pub(super) enum Work {
    Start {
        device: String,
        feature: String,
        facing: String,
        token: String,
        socket: oneshot::Receiver<SecureStream>,
        cancel: watch::Receiver<bool>,
        done: watch::Sender<bool>,
    },
    Stop {
        done: Option<watch::Receiver<bool>>,
    },
}
pub(super) fn cancel_device(state: &State, device: &str) {
    for session in state.inputs.values().filter(|s| s.device == device) {
        session.stop.send(true).ok();
    }
}
pub(super) fn cancel_feature(state: &State, device: &str, feature: &str) {
    if let Some(s) = state.inputs.get(feature).filter(|s| s.device == device) {
        s.stop.send(true).ok();
    }
}
pub(super) fn cancel_generation(state: &State, device: &str, generation: &str) {
    for s in state
        .inputs
        .values()
        .filter(|s| s.device == device && s.generation == generation)
    {
        s.stop.send(true).ok();
    }
}
pub(super) fn prepare(
    state: &mut State,
    device: &str,
    feature: &str,
    action: &str,
    data: &Value,
    operation: &str,
) -> Result<Work> {
    if action == "stop" {
        cancel_feature(state, device, feature);
        return Ok(Work::Stop {
            done: state
                .inputs
                .get(feature)
                .filter(|s| s.device == device)
                .map(|s| s.done.clone()),
        });
    }
    ensure!(
        !state.inputs.contains_key(feature),
        "Stop the current phone {feature} first"
    );
    let link = state
        .sessions
        .get(device)
        .and_then(|s| s.select(Workload::Bulk))
        .context("Phone disconnected")?;
    // Camera JPEG and 48 kHz PCM share no control/file queues. LAN is required
    // rather than silently saturating a Bluetooth control connection.
    ensure!(
        link.kind == Kind::Lan,
        "Connect Wi-Fi / LAN to use the phone {feature}"
    );
    let generation = link.generation.clone();
    let token = hex::encode(unity_security::random_bytes());
    let (tx, socket) = oneshot::channel();
    let (stop, cancel) = watch::channel(false);
    let (done, finished) = watch::channel(false);
    let facing = data["facing"].as_str().unwrap_or("back").to_string();
    state.inputs.insert(
        feature.into(),
        Session {
            device: device.into(),
            generation,
            token: token.clone(),
            socket: Some(tx),
            operation: operation.into(),
            stop,
            done: finished,
            error: String::new(),
        },
    );
    state
        .devices
        .get_mut(device)
        .context("Unknown phone")?
        .state
        .insert(
            feature.into(),
            json!({"state":"starting", "operation":operation, "facing":facing}),
        );
    Ok(Work::Start {
        device: device.into(),
        feature: feature.into(),
        facing,
        token,
        socket,
        cancel,
        done,
    })
}

impl Engine {
    pub(super) async fn accept_input(
        &self,
        version: u32,
        device: &str,
        feature: &str,
        token: &str,
        kind: Kind,
        socket: SecureStream,
    ) -> Result<()> {
        ensure!(
            version == 1
                && matches!(feature, "camera" | "microphone")
                && token.len() == 64
                && unity_protocol::valid_id(device),
            "Invalid phone input identity"
        );
        let mut state = self.state.lock().await;
        let session = state
            .inputs
            .get(feature)
            .context("Phone input was not requested")?;
        let equal = token
            .bytes()
            .zip(session.token.bytes())
            .fold(0u8, |d, (a, b)| d | (a ^ b))
            == 0;
        ensure!(
            equal
                && session.device == device
                && !*session.stop.borrow()
                && kind == Kind::Lan
                && state.trust.devices.contains_key(device)
                && state
                    .sessions
                    .get(device)
                    .and_then(|s| s.generation(&session.generation))
                    .is_some_and(|s| s.kind == kind)
                && state.devices.get(device).is_some_and(|d| d.connected
                    && !d.disabled.iter().any(|f| f == feature)
                    && d.capabilities
                        .iter()
                        .any(|c| c.id == feature && unity_plugins::command_available(c))),
            "Phone input session expired or permission was revoked"
        );
        state
            .inputs
            .get_mut(feature)
            .unwrap()
            .socket
            .take()
            .context("Phone input token already used")?
            .send(socket)
            .map_err(|_| anyhow::anyhow!("Phone input session ended"))
    }
    pub(super) async fn input_failed(
        &self,
        device: &str,
        generation: &str,
        operation: &str,
        error: &str,
    ) -> bool {
        let mut state = self.state.lock().await;
        if let Some(session) = state
            .inputs
            .values_mut()
            .find(|s| s.device == device && s.generation == generation && s.operation == operation)
        {
            session.error = error.chars().take(512).collect();
            session.stop.send(true).ok();
            true
        } else {
            false
        }
    }
    pub(super) async fn run_input(&self, operation: &str, tx: &mpsc::Sender<Message>, work: Work) {
        let Work::Start {
            device,
            feature,
            facing,
            token,
            socket,
            mut cancel,
            done,
        } = work
        else {
            let Work::Stop { mut done } = work else {
                unreachable!()
            };
            let result = async {
                if let Some(done) = &mut done {
                    if !*done.borrow() {
                        timeout(Duration::from_secs(12), done.changed()).await??;
                    }
                }
                Ok::<_, anyhow::Error>(())
            }
            .await;
            self.finish(
                operation,
                result.is_ok(),
                json!({"state":"stopped"}),
                result.err().map(|e| e.to_string()).unwrap_or_default(),
            )
            .await;
            return;
        };
        self.changed.send(device.clone()).ok();
        let mut output = None;
        let result = async {
            if *cancel.borrow() { return Ok(()) }
            output = Some(virtual_input::Output::open(&feature, self.virtual_inputs.clone()).await?);
            tokio::select! {
                _ = cancel.changed() => return Ok(()),
                sent = timeout(Duration::from_secs(5), tx.send(Message::Command { id: operation.into(), feature: feature.clone(), action: "start".into(),
                    data: json!({"request_id":operation,"token":token,"version":1,"facing":facing,"rate":48000,"channels":1,"frames":480,"format":"s16le"}) })) => { sent??; }
            }
            let mut socket = tokio::select! {
                _ = cancel.changed() => return Ok(()),
                result = timeout(Duration::from_secs(120), socket) => result.context("Approve phone camera/microphone use on the phone, then try again")??,
            };
            if *cancel.borrow() { return Ok(()) }
            timeout(Duration::from_secs(5), unity_transport::write_frame(&mut socket, &Message::Ready)).await??;
            let output = output.as_mut().unwrap();
            let mut previous = None;
            loop {
                if *cancel.borrow() { return Ok(()) }
                let read = async {
                    if feature == "camera" { Ok(super::screen_session::read_jpeg(&mut socket).await?.jpeg) }
                    else {
                        let sequence = socket.read_u64().await?;
                        ensure!(sequence <= i64::MAX as u64 && previous.is_none_or(|p| sequence > p), "Invalid microphone packet sequence");
                        previous = Some(sequence);
                        let mut pcm = vec![0; 960]; // 480 mono s16le frames = 10 ms
                        socket.read_exact(&mut pcm).await?;
                        Ok::<_, anyhow::Error>(pcm)
                    }
                };
                let bytes = tokio::select! {
                    _ = cancel.changed() => return Ok(()),
                    result = timeout(Duration::from_secs(5), read) => result.context("Phone input stopped sending data")??,
                };
                tokio::select! { _ = cancel.changed() => return Ok(()), result = output.write(&bytes) => result? }
                let first = {
                    let mut state = self.state.lock().await;
                    if let Some(d) = state.devices.get_mut(&device).filter(|d| !d.disabled.iter().any(|f| f == &feature)) {
                        let input = d.state.entry(feature.clone()).or_default();
                        if input["state"] == "starting" {
                            *input = json!({"state":"streaming","operation":operation,"device":output.name,"facing":facing}); true
                        } else { false }
                    } else { false }
                };
                if first {
                    self.finish(operation, true, json!({"state":"streaming","device":output.name}), String::new()).await;
                    self.changed.send(device.clone()).ok();
                }
            }
        }.await;
        let cleanup = if let Some(output) = &mut output {
            output.close().await
        } else {
            Ok(())
        };
        tx.try_send(Message::Command {
            id: uuid::Uuid::new_v4().simple().to_string(),
            feature: feature.clone(),
            action: "stop".into(),
            data: json!({"request_id":operation}),
        })
        .ok();
        let mut state = self.state.lock().await;
        let reported = state
            .inputs
            .get(&feature)
            .filter(|s| s.operation == operation)
            .map(|s| s.error.clone())
            .unwrap_or_default();
        let error = if reported.is_empty() {
            result
                .and(cleanup)
                .err()
                .map(|e| e.to_string())
                .unwrap_or_default()
        } else {
            reported
        };
        if state
            .inputs
            .get(&feature)
            .is_some_and(|s| s.operation == operation)
        {
            state.inputs.remove(&feature);
            if let Some(d) = state
                .devices
                .get_mut(&device)
                .filter(|d| d.connected && !d.disabled.iter().any(|f| f == &feature))
            {
                d.state.insert(feature, json!({"state":if error.is_empty(){"stopped"}else{"failed"},"error":error,"operation":operation}));
            }
        }
        drop(state);
        self.finish(
            operation,
            error.is_empty(),
            json!({"state":"stopped"}),
            error,
        )
        .await;
        self.changed.send(device).ok();
        done.send(true).ok();
    }
    pub async fn shutdown_inputs(&self) {
        if let Some(task) = self.virtual_input_task.lock().await.take() {
            task.abort();
            task.await.ok();
        }
        let sessions: Vec<_> = self
            .state
            .lock()
            .await
            .inputs
            .values()
            .map(|s| {
                s.stop.send(true).ok();
                s.done.clone()
            })
            .collect();
        for mut done in sessions {
            if !*done.borrow() {
                timeout(Duration::from_secs(12), done.changed()).await.ok();
            }
        }
        self.virtual_inputs.shutdown().await;
    }
}
