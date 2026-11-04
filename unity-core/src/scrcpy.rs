//! Upstream scrcpy owns video and input. Unity supplies only authenticated tunnels.
use super::{Engine, State};
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::{path::PathBuf, sync::Arc, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, BufReader},
    net::TcpListener,
    process::Command,
    sync::{mpsc, oneshot, watch},
    task::JoinSet,
    time::timeout,
};
use unity_protocol::Message;
use unity_transport::{Kind, SecureStream, Workload};

pub(super) struct Session {
    pub operation: String,
    generation: String,
    token: String,
    sockets: Vec<Option<oneshot::Sender<SecureStream>>>,
    pub stop: watch::Sender<bool>,
    done: watch::Receiver<bool>,
    error: String,
}
pub(super) enum Work {
    Start {
        device: String,
        token: String,
        control: bool,
        sockets: Vec<oneshot::Receiver<SecureStream>>,
        cancel: watch::Receiver<bool>,
        done: watch::Sender<bool>,
    },
    Stop {
        done: Option<watch::Receiver<bool>>,
    },
}
pub(super) fn cancel_device(state: &State, device: &str) {
    if let Some(session) = state.scrcpy.get(device) {
        session.stop.send(true).ok();
    }
}
pub(super) fn cancel_generation(state: &State, device: &str, generation: &str) {
    if state
        .scrcpy
        .get(device)
        .is_some_and(|s| s.generation == generation)
    {
        cancel_device(state, device);
    }
}
pub(super) fn prepare(
    state: &mut State,
    device: &str,
    action: &str,
    data: &Value,
    op: &str,
) -> Result<Work> {
    if action == "stop" {
        cancel_device(state, device);
        return Ok(Work::Stop {
            done: state.scrcpy.get(device).map(|s| s.done.clone()),
        });
    }
    if state.scrcpy.contains_key(device) {
        bail!("Stop the current scrcpy session first")
    }
    let generation = state
        .sessions
        .get(device)
        .and_then(|s| s.select(Workload::Bulk))
        .context("Phone disconnected")?
        .generation
        .clone();
    let control = data["control"] != false;
    let token = hex::encode(unity_security::random_bytes());
    let (stop, cancel) = watch::channel(false);
    let (done, finished) = watch::channel(false);
    let mut senders = Vec::new();
    let mut sockets = Vec::new();
    for _ in 0..if control { 2 } else { 1 } {
        let (tx, rx) = oneshot::channel();
        senders.push(Some(tx));
        sockets.push(rx);
    }
    state.scrcpy.insert(
        device.into(),
        Session {
            operation: op.into(),
            generation,
            token: token.clone(),
            sockets: senders,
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
            "scrcpy".into(),
            json!({"state":"starting","session_id":op,"control":control}),
        );
    Ok(Work::Start {
        device: device.into(),
        token,
        control,
        sockets,
        cancel,
        done,
    })
}
fn helper_path() -> Result<PathBuf> {
    let installed = std::env::current_exe()?.with_file_name("scrcpy-bridge.py");
    if installed.is_file() {
        return Ok(installed);
    }
    if cfg!(debug_assertions) {
        return Ok(
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../unity-screen/scrcpy-bridge.py")
        );
    }
    bail!("Install the scrcpy bridge with the Unity daemon")
}

fn stream_error(error: anyhow::Error) -> String {
    if error
        .downcast_ref::<std::io::Error>()
        .is_some_and(|e| e.kind() == std::io::ErrorKind::UnexpectedEof)
    {
        return "Phone closed the scrcpy connection unexpectedly. Check Shizuku on the phone, then reopen sharing.".into();
    }
    error.to_string()
}

impl Engine {
    pub(super) async fn scrcpy_failed(
        &self,
        device: &str,
        generation: &str,
        op: &str,
        error: &str,
    ) -> bool {
        let mut state = self.state.lock().await;
        let Some(session) = state
            .scrcpy
            .get_mut(device)
            .filter(|s| s.operation == op && s.generation == generation)
        else {
            return false;
        };
        session.error = error.chars().take(512).collect();
        session.stop.send(true).ok();
        true
    }
    pub(super) async fn accept_scrcpy(
        &self,
        version: u32,
        device: &str,
        token: &str,
        channel: u8,
        kind: Kind,
        socket: SecureStream,
    ) -> Result<()> {
        if version != 1 || !unity_protocol::valid_id(device) || token.len() != 64 {
            bail!("Invalid scrcpy stream identity")
        }
        let mut state = self.state.lock().await;
        let session = state
            .scrcpy
            .get(device)
            .context("scrcpy was not requested")?;
        let equal = token
            .bytes()
            .zip(session.token.bytes())
            .fold(0u8, |a, (b, c)| a | (b ^ c))
            == 0;
        let enabled = state
            .devices
            .get(device)
            .is_some_and(|d| d.connected && !d.disabled.iter().any(|f| f == "scrcpy"));
        if !equal
            || !enabled
            || *session.stop.borrow()
            || !state.trust.devices.contains_key(device)
            || state.sessions.get(device).is_none_or(|s| {
                s.generation(&session.generation)
                    .is_none_or(|s| s.kind != kind)
            })
        {
            bail!("scrcpy session expired or not authorized")
        }
        state
            .scrcpy
            .get_mut(device)
            .unwrap()
            .sockets
            .get_mut(channel as usize)
            .context("Invalid scrcpy channel")?
            .take()
            .context("scrcpy channel token already used")?
            .send(socket)
            .map_err(|_| anyhow::anyhow!("scrcpy session ended"))
    }

    pub(super) async fn run_scrcpy(
        self: &Arc<Self>,
        op: &str,
        tx: &mpsc::Sender<Message>,
        work: Work,
    ) {
        match work {
            Work::Stop { mut done } => {
                let result = async {
                    if let Some(done) = &mut done {
                        if !*done.borrow() {
                            timeout(Duration::from_secs(6), done.changed()).await??;
                        }
                    }
                    Ok::<_, anyhow::Error>(())
                }
                .await;
                self.finish(
                    op,
                    result.is_ok(),
                    json!({"state":"stopped"}),
                    result.err().map(|e| e.to_string()).unwrap_or_default(),
                )
                .await;
            }
            Work::Start {
                device,
                token,
                control,
                sockets,
                mut cancel,
                done,
            } => {
                self.changed.send(device.clone()).ok();
                let mut relays = JoinSet::new();
                let result = async {
                    let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0)).await?;
                    let mut command = Command::new("/usr/bin/python3");
                    command.envs(crate::desktop::environment().await);
                    command.arg(helper_path()?).arg("--device").arg(&device).arg("--port").arg(listener.local_addr()?.port().to_string());
                    if control { command.arg("--control"); }
                    let mut child = command.stdin(std::process::Stdio::piped()).stdout(std::process::Stdio::piped())
                        .stderr(std::process::Stdio::inherit()).kill_on_drop(true).spawn()?;
                    let lifeline = child.stdin.take();
                    let mut lines = BufReader::new(child.stdout.take().context("scrcpy startup pipe missing")?).lines();
                    let connect = async {
                        let line = timeout(Duration::from_secs(15), lines.next_line()).await??.context("scrcpy failed to start; run setup-scrcpy.py")?;
                        let request: Value = serde_json::from_str(&line)?;
                        let scid = request["scid"].as_str().context("scrcpy session ID missing")?;
                        if request["version"] != "5.0.1" || request["type"] != "start" || scid.len() != 8
                            || !scid.bytes().all(|b| b.is_ascii_hexdigit()) || u32::from_str_radix(scid, 16)? > i32::MAX as u32 {
                            bail!("Unexpected scrcpy bootstrap")
                        }
                        tx.send(Message::Command { id: op.into(), feature: "scrcpy".into(), action: "start".into(),
                            data: json!({"request_id":op,"token":token,"version":"5.0.1","scid":scid,"control":control}) }).await?;
                        for remote in sockets {
                            let (mut local, _) = timeout(Duration::from_secs(20), listener.accept()).await??;
                            let mut remote = timeout(Duration::from_secs(20), remote).await??;
                            local.set_nodelay(true)?;
                            relays.spawn(async move {
                                tokio::io::copy_bidirectional(&mut local, &mut remote).await?;
                                Ok::<_, anyhow::Error>(())
                            });
                        }
                        drop(listener);
                        self.state.lock().await.devices.get_mut(&device).context("Phone disconnected")?.state.insert("scrcpy".into(),
                            json!({"state":"streaming","session_id":op,"control":control}));
                        self.finish(op, true, json!({"state":"streaming","backend":"scrcpy","control":control}), String::new()).await;
                        self.changed.send(device.clone()).ok();
                        // Either channel closing ends the whole session, including held input.
                        relays.join_next().await.context("scrcpy channels missing")??
                    };
                    let result = tokio::select! {
                        result = connect => result,
                        _ = cancel.changed() => Ok(()),
                        status = child.wait() => { let status = status?; if status.success() { Ok(()) } else { Err(anyhow::anyhow!("scrcpy viewer exited: {status}")) } },
                    };
                    drop(lifeline);
                    if timeout(Duration::from_secs(2), child.wait()).await.is_err() { child.kill().await.ok(); }
                    result
                }.await;
                relays.shutdown().await;
                tx.try_send(Message::Command {
                    id: uuid::Uuid::new_v4().simple().to_string(),
                    feature: "scrcpy".into(),
                    action: "stop".into(),
                    data: json!({"session_id":op}),
                })
                .ok();
                let mut state = self.state.lock().await;
                let reported = state
                    .scrcpy
                    .get(&device)
                    .filter(|s| s.operation == op)
                    .map(|s| s.error.clone())
                    .unwrap_or_default();
                let error = if reported.is_empty() {
                    result.err().map(stream_error).unwrap_or_default()
                } else {
                    reported
                };
                if state.scrcpy.get(&device).is_some_and(|s| s.operation == op) {
                    state.scrcpy.remove(&device);
                    if let Some(d) = state.devices.get_mut(&device) {
                        d.state.insert("scrcpy".into(), json!({"state":if error.is_empty(){"stopped"}else{"failed"},"error":error}));
                    }
                }
                drop(state);
                self.finish(
                    op,
                    false,
                    Value::Null,
                    if error.is_empty() {
                        "scrcpy stopped before connecting".into()
                    } else {
                        error
                    },
                )
                .await;
                self.changed.send(device).ok();
                done.send(true).ok();
            }
        }
    }

    pub async fn shutdown_scrcpy(&self) {
        let sessions: Vec<_> = self
            .state
            .lock()
            .await
            .scrcpy
            .values()
            .map(|s| {
                s.stop.send(true).ok();
                s.done.clone()
            })
            .collect();
        for mut done in sessions {
            if !*done.borrow() {
                timeout(Duration::from_secs(6), done.changed()).await.ok();
            }
        }
    }
}
