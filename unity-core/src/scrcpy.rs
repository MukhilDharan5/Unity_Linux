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
    device: String,
    view: Value,
    generation: String,
    token: String,
    sockets: Vec<Option<oneshot::Sender<SecureStream>>>,
    pub stop: watch::Sender<bool>,
    done: watch::Receiver<bool>,
    error: String,
    app: Option<String>,
    desktop: bool,
}
pub(super) enum Work {
    Start {
        device: String,
        token: String,
        control: bool,
        app: Option<String>,
        desktop: bool,
        desktop_mode: String,
        resizable: bool,
        screen_off: bool,
        sockets: Vec<oneshot::Receiver<SecureStream>>,
        cancel: watch::Receiver<bool>,
        done: watch::Sender<bool>,
    },
    Stop {
        done: Vec<watch::Receiver<bool>>,
    },
}
pub(super) fn cancel_device(state: &State, device: &str) {
    for session in state.scrcpy.values().filter(|s| s.device == device) {
        session.stop.send(true).ok();
    }
}
pub(super) fn cancel_operation(state: &State, device: &str, operation: &str) {
    if let Some(session) = state.scrcpy.get(operation).filter(|s| s.device == device) {
        session.stop.send(true).ok();
    }
}
pub(super) fn cancel_apps(state: &State, device: &str) {
    for session in state
        .scrcpy
        .values()
        .filter(|s| s.device == device && (s.app.is_some() || s.desktop))
    {
        session.stop.send(true).ok();
    }
}
pub(super) fn cancel_generation(state: &State, device: &str, generation: &str) {
    for session in state
        .scrcpy
        .values()
        .filter(|s| s.device == device && s.generation == generation)
    {
        session.stop.send(true).ok();
    }
}
fn refresh_state(state: &mut State, device: &str, error: &str) {
    let mut views: Vec<_> = state
        .scrcpy
        .values()
        .filter(|s| s.device == device)
        .map(|s| s.view.clone())
        .collect();
    views.sort_by(|a, b| a["session_id"].as_str().cmp(&b["session_id"].as_str()));
    let mut summary = views.first().cloned().unwrap_or_else(
        || json!({"state":if error.is_empty(){"stopped"}else{"failed"},"error":error}),
    );
    if !views.is_empty() {
        summary["state"] = json!(if views.iter().any(|v| v["state"] == "streaming") {
            "streaming"
        } else {
            "starting"
        });
        if !error.is_empty() {
            summary["last_error"] = json!(error);
        }
    }
    summary["session_count"] = json!(views.len());
    summary["sessions"] = json!(views);
    if let Some(phone) = state.devices.get_mut(device) {
        phone.state.insert("scrcpy".into(), summary);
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
        let selected = data["session_id"].as_str();
        let done = state
            .scrcpy
            .values()
            .filter(|s| s.device == device && selected.is_none_or(|id| s.operation == id))
            .map(|s| {
                s.stop.send(true).ok();
                s.done.clone()
            })
            .collect();
        return Ok(Work::Stop { done });
    }
    let existing: Vec<_> = state
        .scrcpy
        .values()
        .filter(|s| s.device == device)
        .collect();
    let requested_app = data["app"].as_str();
    if !existing.is_empty() {
        if requested_app.is_none() || existing.iter().any(|s| s.app.is_none()) {
            bail!("Stop screen sharing or the desktop before opening app windows")
        }
        if existing.iter().any(|s| s.app.as_deref() == requested_app) {
            bail!("This phone app is already open; select its window in the task switcher")
        }
    }
    let generation = state
        .sessions
        .get(device)
        .and_then(|s| s.select(Workload::Bulk))
        .context("Phone disconnected")?
        .generation
        .clone();
    let control = data["control"] != false;
    let app = data["app"].as_str().map(str::to_owned);
    let screen_off = data["screen_off"] == true;
    let desktop = data["desktop"] == true;
    let desktop_mode = data["desktop_mode"]
        .as_str()
        .unwrap_or("android")
        .to_owned();
    let resizable = data["resizable"]
        .as_bool()
        .unwrap_or(app.is_some() || desktop);
    if app.is_some() || desktop {
        let phone = state.devices.get(device).context("Unknown phone")?;
        if phone.disabled.iter().any(|f| f == "apps")
            || !phone
                .capabilities
                .iter()
                .any(|c| c.id == "apps" && unity_plugins::command_available(c))
        {
            bail!("Enable Phone apps on the phone and update both Unity apps")
        }
    }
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
        op.into(),
        Session {
            operation: op.into(),
            device: device.into(),
            view: json!({"state":"starting","session_id":op,"control":control,"app":app,"desktop":desktop,"desktop_mode":desktop_mode,"resizable":resizable,"screen_off":screen_off}),
            generation,
            token: token.clone(),
            sockets: senders,
            stop,
            done: finished,
            error: String::new(),
            app: app.clone(),
            desktop,
        },
    );
    refresh_state(state, device, "");
    Ok(Work::Start {
        device: device.into(),
        token,
        control,
        app,
        desktop,
        desktop_mode,
        resizable,
        screen_off,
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
            .get_mut(op)
            .filter(|s| s.device == device && s.generation == generation)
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
            .values()
            .find(|s| {
                s.device == device
                    && token
                        .bytes()
                        .zip(s.token.bytes())
                        .fold(0u8, |a, (b, c)| a | (b ^ c))
                        == 0
            })
            .context("scrcpy was not requested")?;
        let operation = session.operation.clone();
        let enabled = state
            .devices
            .get(device)
            .is_some_and(|d| d.connected && !d.disabled.iter().any(|f| f == "scrcpy"));
        if !enabled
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
            .get_mut(&operation)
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
            Work::Stop { done } => {
                let result = async {
                    for mut done in done {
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
                app,
                desktop,
                desktop_mode,
                resizable,
                screen_off,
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
                    if let Some(app) = &app { command.arg("--app").arg(app); }
                    if desktop { command.arg("--desktop").arg("--desktop-mode").arg(&desktop_mode); }
                    if resizable { command.arg("--resizable"); }
                    if screen_off { command.arg("--screen-off"); }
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
                        let mut data = json!({"request_id":op,"token":token,"version":"5.0.1","scid":scid,"control":control});
                        // Leave the legacy request unchanged for older companions.
                        if let Some(app) = &app { data["app"] = json!(app); }
                        if desktop { data["desktop"] = json!(true); data["desktop_mode"] = json!(desktop_mode); }
                        if resizable { data["resizable"] = json!(true); }
                        if screen_off { data["screen_off"] = json!(true); }
                        tx.send(Message::Command { id: op.into(), feature: "scrcpy".into(), action: "start".into(), data }).await?;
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
                        {
                            let mut state = self.state.lock().await;
                            if let Some(session) = state.scrcpy.get_mut(op) { session.view["state"] = json!("streaming"); }
                            refresh_state(&mut state, &device, "");
                        }
                        self.finish(op, true, json!({"state":"streaming","backend":"scrcpy","control":control,"app":app,"desktop":desktop,"desktop_mode":desktop_mode,"resizable":resizable,"screen_off":screen_off}), String::new()).await;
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
                    .get(op)
                    .map(|s| s.error.clone())
                    .unwrap_or_default();
                let error = if reported.is_empty() {
                    result.err().map(stream_error).unwrap_or_default()
                } else {
                    reported
                };
                state.scrcpy.remove(op);
                refresh_state(&mut state, &device, &error);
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
