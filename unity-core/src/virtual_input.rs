//! OS capture endpoints. No changes to the user's default microphone or speakers.
use anyhow::{ensure, Context, Result};
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
    time::Duration,
};
use tokio::{
    io::AsyncWriteExt,
    process::{Child, Command},
    sync::{watch, Mutex},
    time::timeout,
};

const SINK: &str = "unity_phone_microphone_feed";
const SOURCE: &str = "unity_phone_microphone";
pub const CAMERA_LABEL: &str = "Unity Phone Camera";
const IDLE_CAMERA: &[u8] = include_bytes!("../assets/phone-camera-idle.jpg");

async fn pactl(args: &[&str]) -> Result<String> {
    let output = timeout(
        Duration::from_secs(3),
        Command::new("pactl").args(args).kill_on_drop(true).output(),
    )
    .await
    .context("Audio server timed out")?
    .context("Install pulseaudio-utils for the phone microphone")?;
    ensure!(
        output.status.success(),
        "Phone microphone: {}",
        String::from_utf8_lossy(&output.stderr).trim()
    );
    Ok(String::from_utf8(output.stdout)?.trim().into())
}

// Match both the module type and exact owned argument before unloading. Module
// numbers can be reused after an audio-server restart.
pub async fn recover_microphone() -> Result<()> {
    // Some pactl/PipeWire versions omit module indices in JSON output; the
    // short listing retains the server index needed for unloading.
    let modules = pactl(&["list", "short", "modules"]).await?;
    for (name, argument) in [
        ("module-remap-source", format!("source_name={SOURCE}")),
        ("module-null-sink", format!("sink_name={SINK}")),
    ] {
        for module in modules.lines() {
            let mut fields = module.split_whitespace();
            let Some(index) = fields.next().filter(|v| v.parse::<u32>().is_ok()) else {
                continue;
            };
            if fields.next() == Some(name) && fields.any(|a| a == argument) {
                index.parse::<u32>().context("Invalid audio module index")?;
                pactl(&["unload-module", index]).await?;
            }
        }
    }
    Ok(())
}

pub fn camera_device(root: &Path, dev: &Path) -> Result<PathBuf> {
    // Only our named virtual device may be opened for writing. Never select the
    // first /dev/video* node, which could be the laptop's physical camera.
    for entry in
        std::fs::read_dir(root).context("Set up v4l2loopback with scripts/setup-phone-camera.py")?
    {
        let entry = entry?;
        let name = entry.file_name();
        let name = name.to_str().unwrap_or_default();
        if name
            .strip_prefix("video")
            .is_some_and(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
            && std::fs::read_to_string(entry.path().join("name"))
                .unwrap_or_default()
                .trim()
                == CAMERA_LABEL
        {
            return Ok(dev.join(name));
        }
    }
    anyhow::bail!("Phone camera is not set up. Run scripts/setup-phone-camera.py; then start again")
}

// Native endpoints belong to the daemon, not a sharing session. In particular,
// exclusive_caps webcams need a live writer even while displaying a blank
// frame, otherwise browsers and PipeWire stop treating them as capture devices.
#[derive(Default)]
pub struct Backend {
    camera: Mutex<Option<Child>>,
    camera_portal: Mutex<Option<Child>>,
    camera_active: AtomicBool,
    microphone: Mutex<()>,
}

impl Backend {
    async fn ensure_microphone(&self) -> Result<()> {
        let _guard = self.microphone.lock().await;
        let sources: Vec<serde_json::Value> =
            serde_json::from_str(&pactl(&["--format=json", "list", "sources"]).await?)?;
        let native = sources.iter().any(|source| {
            source["name"] == SOURCE
                && source["properties"]["node.virtual"].as_str() == Some("false")
        });
        let feed = sources
            .iter()
            .any(|source| source["name"] == format!("{SINK}.monitor"));
        if native && feed {
            return Ok(());
        }
        recover_microphone().await?;
        let result = async {
            pactl(&["load-module", "module-null-sink", &format!("sink_name={SINK}"),
                "sink_properties=\"device.description='Unity Phone Microphone Feed' node.hidden=true priority.session=0\"",
                "rate=48000", "channels=1", "channel_map=mono"]).await?;
            pactl(&["load-module", "module-remap-source", &format!("master={SINK}.monitor"),
                &format!("source_name={SOURCE}"),
                "source_properties=\"device.description='Unity Phone Microphone' device.class=sound device.icon_name=audio-input-microphone node.virtual=false priority.session=1\"",
                "rate=48000", "channels=1", "master_channel_map=mono", "channel_map=mono", "remix=no"]).await?;
            Ok(())
        }.await;
        if result.is_err() {
            recover_microphone().await.ok();
        }
        result
    }

    async fn ensure_camera(&self) -> Result<()> {
        if std::env::var_os("UNITY_PHONE_CAMERA_DISABLED").is_some() {
            anyhow::bail!("Phone camera publishing is disabled in this environment");
        }
        let mut camera = self.camera.lock().await;
        if let Some(child) = camera.as_mut() {
            if child.try_wait()?.is_none() {
                return Ok(());
            }
            camera.take();
        }
        let device = camera_device(
            Path::new("/sys/devices/virtual/video4linux"),
            Path::new("/dev"),
        )?;
        let controls = timeout(
            Duration::from_secs(3),
            Command::new("v4l2-ctl")
                .arg("-d")
                .arg(&device)
                .arg("--set-ctrl=keep_format=0,timeout=2000,sustain_framerate=1")
                .kill_on_drop(true)
                .output(),
        )
        .await??;
        ensure!(
            controls.status.success(),
            "Could not configure Unity Phone Camera: {}",
            String::from_utf8_lossy(&controls.stderr)
        );
        let mut child = Command::new("ffmpeg");
        child.args(["-hide_banner", "-loglevel", "error", "-nostdin", "-probesize", "32", "-analyzeduration", "0",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", "15", "-i", "pipe:0",
            "-an", "-vf", "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1280:720:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            "-threads", "1", "-f", "v4l2"]).arg(&device);
        let mut child = child
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::inherit())
            .kill_on_drop(true)
            .spawn()
            .context("Install FFmpeg for the phone camera")?;
        blank_camera(&mut child).await?;
        timeout(Duration::from_secs(3), async {
            loop {
                ensure!(child.try_wait()?.is_none(), "Phone camera publisher exited");
                let format = Command::new("v4l2-ctl")
                    .arg("-d")
                    .arg(&device)
                    .arg("--get-fmt-video")
                    .kill_on_drop(true)
                    .output()
                    .await?;
                if format.status.success() {
                    return Ok::<_, anyhow::Error>(());
                }
                tokio::time::sleep(Duration::from_millis(25)).await;
            }
        })
        .await
        .context("Phone camera did not become capture-capable")??;
        *camera = Some(child);
        Ok(())
    }

    async fn ensure_camera_portal(&self) -> Result<()> {
        let device = camera_device(
            Path::new("/sys/devices/virtual/video4linux"),
            Path::new("/dev"),
        )?;
        let listing = timeout(
            Duration::from_secs(3),
            Command::new("pw-dump").kill_on_drop(true).output(),
        )
        .await??;
        ensure!(
            listing.status.success(),
            "PipeWire camera discovery is unavailable"
        );
        let nodes: Vec<serde_json::Value> = serde_json::from_slice(&listing.stdout)?;
        let monitored = nodes.iter().any(|node| {
            let props = &node["info"]["props"];
            props["media.class"] == "Video/Source"
                && props["api.v4l2.path"].as_str() == device.to_str()
                && props["node.name"] != "unity_phone_camera"
        });
        let mut publisher = self.camera_portal.lock().await;
        if monitored {
            if let Some(mut child) = publisher.take() {
                child.kill().await.ok();
                child.wait().await.ok();
            }
            return Ok(());
        }
        if let Some(child) = publisher.as_mut() {
            if child.try_wait()?.is_none() {
                return Ok(());
            }
            publisher.take();
        }
        // Older loopback drivers do not notify udev when switching from output
        // to capture, leaving WirePlumber with an output-only device. Export a
        // native source on this client connection until the monitor supplies one.
        // No linger flag: crashes and server restarts cannot leave stale nodes.
        let props = serde_json::json!({
            "factory.name":"api.v4l2.source", "api.v4l2.path":device,
            "device.api":"v4l2", "node.name":"unity_phone_camera",
            "node.description":CAMERA_LABEL, "media.class":"Video/Source",
            "media.role":"Camera", "node.pause-on-idle":false, "priority.session":1,
        });
        *publisher = Some(
            Command::new("pw-cli")
                .args(["-m", "create-node", "spa-node-factory", &props.to_string()])
                .stdin(Stdio::piped())
                .stdout(Stdio::null())
                .stderr(Stdio::inherit())
                .kill_on_drop(true)
                .spawn()?,
        );
        Ok(())
    }

    pub async fn initialize(&self) {
        if let Err(error) = self.ensure_microphone().await {
            tracing::debug!(%error, "Phone microphone publisher unavailable; will retry");
        }
        if let Err(error) = self.ensure_camera().await {
            // Drop an exited writer so the next attempt can recreate it.
            self.camera.lock().await.take();
            tracing::debug!(%error, "Phone camera publisher unavailable; will retry");
        } else if let Err(error) = self.ensure_camera_portal().await {
            tracing::debug!(%error, "PipeWire camera publisher unavailable; will retry");
        }
    }

    pub async fn run(&self, mut stop: watch::Receiver<bool>) {
        let mut retry = tokio::time::interval(Duration::from_secs(10));
        retry.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut idle = tokio::time::interval(Duration::from_secs(1));
        idle.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        retry.tick().await;
        while !*stop.borrow() {
            tokio::select! {
                _ = stop.changed() => break,
                _ = retry.tick() => self.initialize().await,
                _ = idle.tick() => {
                    let mut camera = self.camera.lock().await;
                    if !self.camera_active.load(Ordering::Acquire) {
                        if let Some(child) = camera.as_mut() {
                            // PipeWire needs fresh buffers to complete opening an
                            // idle camera. One small blank JPEG per second also
                            // prevents the driver's null-frame timeout.
                            if write_child(child, IDLE_CAMERA).await.is_err() {
                                camera.take();
                            }
                        }
                    }
                }
            }
        }
    }

    pub async fn shutdown(&self) {
        if let Some(mut child) = self.camera_portal.lock().await.take() {
            child.kill().await.ok();
            child.wait().await.ok();
        }
        if let Some(mut child) = self.camera.lock().await.take() {
            child.kill().await.ok();
            child.wait().await.ok();
        }
        let _guard = self.microphone.lock().await;
        recover_microphone().await.ok();
    }
}

async fn write_child(child: &mut Child, bytes: &[u8]) -> Result<()> {
    if let Some(status) = child.try_wait()? {
        anyhow::bail!("Virtual input exited ({status}); check camera setup or audio server")
    }
    timeout(
        Duration::from_secs(2),
        child
            .stdin
            .as_mut()
            .context("Virtual input pipe closed")?
            .write_all(bytes),
    )
    .await
    .context("Virtual input stalled")??;
    Ok(())
}

async fn blank_camera(child: &mut Child) -> Result<()> {
    // Prime the MJPEG decoder, including its one-frame input lookahead. The
    // driver sustains this frame between the low-frequency idle updates.
    for _ in 0..3 {
        write_child(child, IDLE_CAMERA).await?;
    }
    Ok(())
}

pub struct Output {
    child: Option<Child>,
    backend: Arc<Backend>,
    microphone: bool,
    pub name: String,
}
impl Output {
    pub async fn open(kind: &str, backend: Arc<Backend>) -> Result<Self> {
        let microphone = kind == "microphone";
        let mut output = Self {
            child: None,
            backend,
            microphone,
            name: if microphone {
                "Unity Phone Microphone".into()
            } else {
                CAMERA_LABEL.into()
            },
        };
        let result = async {
            if microphone {
                output.backend.ensure_microphone().await?;
                let mut c = Command::new("pacat");
                c.args([
                    "--playback",
                    "--raw",
                    "--format=s16le",
                    "--rate=48000",
                    "--channels=1",
                    "--latency-msec=40",
                    "--process-time-msec=10",
                    &format!("--device={SINK}"),
                    "--stream-name=Unity Phone Microphone",
                ]);
                output.child = Some(
                    c.stdin(Stdio::piped())
                        .stdout(Stdio::null())
                        .stderr(Stdio::inherit())
                        .kill_on_drop(true)
                        .spawn()
                        .context("Install pulseaudio-utils for the phone microphone")?,
                );
            } else {
                output.backend.ensure_camera().await?;
                output.backend.camera_active.store(true, Ordering::Release);
            }
            Ok::<_, anyhow::Error>(())
        }
        .await;
        if let Err(error) = result {
            output.close().await.ok();
            return Err(error);
        }
        Ok(output)
    }
    pub async fn write(&mut self, bytes: &[u8]) -> Result<()> {
        if self.microphone {
            write_child(self.child.as_mut().context("Phone input closed")?, bytes).await
        } else {
            let mut camera = self.backend.camera.lock().await;
            write_child(
                camera.as_mut().context("Phone camera publisher closed")?,
                bytes,
            )
            .await
        }
    }
    pub async fn close(&mut self) -> Result<()> {
        if let Some(mut child) = self.child.take() {
            child.kill().await.ok();
            child.wait().await.ok();
        }
        if !self.microphone {
            let mut camera = self.backend.camera.lock().await;
            self.backend.camera_active.store(false, Ordering::Release);
            if let Some(child) = camera.as_mut() {
                blank_camera(child).await?;
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_named_virtual_camera_is_selected() {
        let root = std::env::temp_dir().join(format!("unity-camera-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(root.join("video0")).unwrap();
        std::fs::write(root.join("video0/name"), "Integrated Webcam\n").unwrap();
        assert!(camera_device(&root, Path::new("/dev")).is_err());
        std::fs::create_dir_all(root.join("video42")).unwrap();
        std::fs::write(root.join("video42/name"), format!("{CAMERA_LABEL}\n")).unwrap();
        assert_eq!(
            camera_device(&root, Path::new("/dev")).unwrap(),
            Path::new("/dev/video42")
        );
        std::fs::remove_dir_all(root).unwrap();
    }
}
