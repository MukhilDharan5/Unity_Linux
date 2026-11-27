//! Read connected hardware without opening input, camera or storage devices.
use crate::{call_audio::bt_address, sound::pactl};
use anyhow::{ensure, Context, Result};
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::Path,
    time::{Duration, Instant},
};
use tokio::{process::Command, sync::Mutex, time::timeout};
use unity_plugins::{
    peripherals::{MAX_DEVICES, MODES},
    Plugin,
};
use zbus::{
    fdo::{ManagedObjects, ObjectManagerProxy},
    zvariant::{OwnedObjectPath, OwnedValue},
};

static BLUETOOTH_CONTROL: Mutex<()> = Mutex::const_new(());
static NEARBY: Mutex<Option<(Instant, HashSet<OwnedObjectPath>)>> = Mutex::const_new(None);

#[derive(Serialize)]
struct Peripheral {
    id: String,
    name: String,
    kind: &'static str,
    transport: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    mode: Option<&'static str>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    modes: Vec<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    connected: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    paired: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    link_control: Option<bool>,
}

fn clean_name(name: &str, fallback: &str) -> String {
    let mut clean = String::new();
    for ch in name.chars().filter(|c| !c.is_control()) {
        if clean.len() + ch.len_utf8() > 256 {
            break;
        }
        clean.push(ch);
    }
    let clean = clean.trim();
    if clean.is_empty() {
        fallback.into()
    } else {
        clean.into()
    }
}

fn peripheral(kind: &'static str, transport: &'static str, key: &str, name: &str) -> Peripheral {
    let id = hex::encode(Sha256::digest(format!("{kind}\0{transport}\0{key}")));
    Peripheral {
        id: id[..32].into(),
        name: clean_name(
            name,
            match kind {
                "audio" => "Audio device",
                "keyboard" => "Keyboard",
                "mouse" => "Mouse",
                "webcam" => "Webcam",
                _ => "USB storage",
            },
        ),
        kind,
        transport,
        mode: None,
        modes: Vec::new(),
        connected: None,
        paired: None,
        link_control: None,
    }
}

async fn udev_inventory() -> Result<String> {
    let output = timeout(
        Duration::from_secs(3),
        Command::new("udevadm")
            .args(["info", "--export-db"])
            .kill_on_drop(true)
            .output(),
    )
    .await??;
    ensure!(
        output.status.success(),
        "Cannot read the hardware inventory"
    );
    ensure!(
        output.stdout.len() <= 8 * 1024 * 1024,
        "Hardware inventory is too large"
    );
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}

fn wired_and_input(db: &str) -> Vec<Peripheral> {
    type Properties<'a> = HashMap<&'a str, &'a str>;
    let records: BTreeMap<&str, Properties<'_>> = db
        .split("\n\n")
        .filter_map(|record| {
            let props: Properties<'_> = record
                .lines()
                .filter_map(|line| line.strip_prefix("E: ")?.split_once('='))
                .collect();
            Some((*props.get("DEVPATH")?, props))
        })
        .collect();
    let mut devices = Vec::new();
    for (&path, props) in &records {
        let get = |key| props.get(key).copied().unwrap_or_default();
        if get("ID_INTEGRATION") == "internal" {
            continue;
        }
        let usb = Path::new(path)
            .ancestors()
            .filter_map(|p| p.to_str())
            .filter_map(|p| Some((p, records.get(p)?)))
            .find(|(_, properties)| properties.get("DEVTYPE") == Some(&"usb_device"));
        let parent = Path::new(path)
            .parent()
            .and_then(Path::to_str)
            .and_then(|p| records.get(p));
        let parent_property = |key| parent.and_then(|p| p.get(key)).copied().unwrap_or_default();
        let mut kinds = Vec::new();
        match get("SUBSYSTEM") {
            "input" if get("DEVNAME").starts_with("/dev/input/event") => {
                if get("ID_INPUT_KEYBOARD") == "1" {
                    kinds.push("keyboard");
                }
                if get("ID_INPUT_MOUSE") == "1" && get("ID_INPUT_TOUCHPAD") != "1" {
                    kinds.push("mouse");
                }
            }
            "video4linux" if get("ID_V4L_CAPABILITIES").contains(":capture:") => {
                kinds.push("webcam")
            }
            "block" if get("DEVTYPE") == "disk" => kinds.push("storage"),
            "sound"
                if path
                    .rsplit('/')
                    .next()
                    .is_some_and(|n| n.starts_with("pcmC") && n.ends_with('p')) =>
            {
                kinds.push("audio");
            }
            _ => continue,
        }
        let (transport, key, usb_name) = if let Some((p, usb_props)) = usb {
            if usb_props.get("ID_INTEGRATION") == Some(&"internal") {
                continue;
            }
            (
                "usb",
                p.to_owned(),
                usb_props.get("ID_MODEL").copied().unwrap_or_default(),
            )
        } else if get("ID_BUS") == "bluetooth"
            && !parent_property("UNIQ").trim_matches('"').is_empty()
        {
            (
                "bluetooth",
                parent_property("UNIQ")
                    .trim_matches('"')
                    .to_ascii_uppercase(),
                "",
            )
        } else if get("ID_INTEGRATION") == "external"
            && kinds.iter().any(|k| matches!(*k, "mouse" | "keyboard"))
        {
            ("wired", path.to_owned(), "")
        } else {
            continue;
        };
        let name = [
            parent_property("NAME").trim_matches('"'),
            get("ID_V4L_PRODUCT"),
            get("ID_MODEL"),
            parent_property("ID_MODEL"),
            usb_name,
        ]
        .into_iter()
        .find(|v| !v.is_empty())
        .unwrap_or_default()
        .replace('_', " ");
        for kind in kinds {
            devices.push(peripheral(kind, transport, &key, &name));
        }
    }
    devices
}

async fn bluez_objects(bus: &zbus::Connection) -> Result<ManagedObjects> {
    let proxy = ObjectManagerProxy::builder(bus)
        .destination("org.bluez")?
        .path("/")?
        .build()
        .await?;
    Ok(proxy.get_managed_objects().await?)
}

struct BluetoothDevice {
    path: OwnedObjectPath,
    address: String,
    paired: bool,
    connected: bool,
    available: bool,
    visible: bool,
    row: Peripheral,
}

fn powered_adapters(objects: &ManagedObjects) -> HashSet<&str> {
    objects
        .iter()
        .filter_map(|(path, interfaces)| {
            let properties = interfaces.get("org.bluez.Adapter1")?;
            (properties
                .get("Powered")
                .and_then(|v| bool::try_from(v).ok())
                == Some(true))
            .then_some(path.as_str())
        })
        .collect()
}

fn bluetooth_devices(objects: &ManagedObjects) -> Vec<BluetoothDevice> {
    let adapters = powered_adapters(objects);
    let mut devices = Vec::new();
    for (path, interfaces) in objects {
        let Some(props) = interfaces
            .iter()
            .find_map(|(name, p)| (name.as_str() == "org.bluez.Device1").then_some(p))
        else {
            continue;
        };
        let string = |key| {
            props
                .get(key)
                .and_then(|v| <&str>::try_from(v).ok())
                .unwrap_or_default()
        };
        let flag = |key| {
            props
                .get(key)
                .and_then(|v| bool::try_from(v).ok())
                .unwrap_or(false)
        };
        let connected = flag("Connected");
        let paired = flag("Paired") || flag("Bonded");
        let visible = props.contains_key("RSSI") && !string("Name").is_empty();
        let available = !flag("Blocked")
            && path
                .as_str()
                .rsplit_once('/')
                .is_some_and(|(parent, _)| adapters.contains(parent));
        let address = string("Address").to_ascii_uppercase();
        if !unity_plugins::phone_connectivity::address(&address) {
            continue;
        }
        let class = props
            .get("Class")
            .and_then(|v| u32::try_from(v).ok())
            .unwrap_or_default();
        let services: Vec<String> = props
            .get("UUIDs")
            .and_then(|v| OwnedValue::try_clone(v).ok())
            .and_then(|v| Vec::try_from(v).ok())
            .unwrap_or_default();
        let icon = string("Icon");
        let kind = if matches!(
            icon,
            "audio-headset" | "audio-headphones" | "audio-speakers" | "audio-handsfree"
        ) || services.iter().any(|uuid| {
            matches!(
                uuid.get(..8),
                Some("0000110b" | "00001108" | "0000111e" | "0000184e")
            )
        }) {
            "audio"
        } else if icon == "input-keyboard" || class & 0x1f40 == 0x0540 {
            "keyboard"
        } else if icon == "input-mouse" || class & 0x1f80 == 0x0580 {
            "mouse"
        } else if matches!(icon, "camera-web" | "camera-video") {
            "webcam"
        } else {
            "bluetooth"
        };
        let name = string("Alias");
        let name = if name.is_empty() || name.eq_ignore_ascii_case(&address) {
            "Bluetooth device"
        } else {
            name
        };
        devices.push(BluetoothDevice {
            path: path.clone(),
            connected,
            paired,
            available,
            visible,
            row: peripheral(kind, "bluetooth", &address, name),
            address,
        });
    }
    devices.sort_by(|a, b| {
        (!a.connected, !a.available, a.path.as_str()).cmp(&(
            !b.connected,
            !b.available,
            b.path.as_str(),
        ))
    });
    devices
}

async fn read_bluetooth() -> Result<Vec<BluetoothDevice>> {
    let bus = zbus::Connection::system().await?;
    Ok(bluetooth_devices(&bluez_objects(&bus).await?))
}

async fn exposed(device: &BluetoothDevice) -> bool {
    if device.connected || device.paired {
        return true;
    }
    NEARBY
        .lock()
        .await
        .as_ref()
        .is_some_and(|(until, paths)| Instant::now() < *until && paths.contains(&device.path))
}

async fn scan_bluetooth() -> Result<()> {
    let bus = timeout(Duration::from_secs(3), zbus::Connection::system()).await??;
    let objects = timeout(Duration::from_secs(3), bluez_objects(&bus)).await??;
    let adapters = powered_adapters(&objects);
    let path = adapters
        .into_iter()
        .min()
        .context("Turn on laptop Bluetooth to discover nearby devices")?;
    let adapter = zbus::Proxy::new(&bus, "org.bluez", path, "org.bluez.Adapter1").await?;
    timeout(
        Duration::from_secs(3),
        adapter.call::<_, _, ()>("StartDiscovery", &()),
    )
    .await??;
    tokio::time::sleep(Duration::from_secs(5)).await;
    let observed = timeout(Duration::from_secs(3), bluez_objects(&bus)).await;
    let stopped = timeout(
        Duration::from_secs(3),
        adapter.call::<_, _, ()>("StopDiscovery", &()),
    )
    .await;
    let paths = bluetooth_devices(&observed??)
        .into_iter()
        .filter(|d| d.visible)
        .map(|d| d.path)
        .collect();
    *NEARBY.lock().await = Some((Instant::now() + Duration::from_secs(90), paths));
    stopped??;
    Ok(())
}

async fn cards() -> Result<Vec<Value>> {
    Ok(serde_json::from_str(
        &pactl(&["--format=json", "list", "cards"]).await?,
    )?)
}

fn profile_mode(name: &str, profile: &Value) -> Option<&'static str> {
    let name = name.replace('_', "-");
    if name == "off" {
        Some("off")
    } else if name.starts_with("a2dp-sink") {
        Some("media")
    } else if name.starts_with("headset-head-unit") || name.starts_with("handsfree-head-unit") {
        Some("calls")
    } else if name.starts_with("bap-sink") {
        Some(if profile["sources"].as_u64().unwrap_or_default() > 0 {
            "media_calls"
        } else {
            "media"
        })
    } else {
        None
    }
}

fn available_profile<'a>(card: &'a Value, mode: &str) -> Option<&'a str> {
    card["profiles"]
        .as_object()?
        .iter()
        .filter(|(name, profile)| {
            profile["available"] != false
                && profile["available"] != "no"
                && profile_mode(name, profile) == Some(mode)
        })
        .max_by_key(|(name, profile)| {
            (
                card["active_profile"] == name.as_str(),
                profile["priority"].as_u64().unwrap_or_default(),
            )
        })
        .map(|(name, _)| name.as_str())
}

fn bluetooth_card<'a>(cards: &'a [Value], address: &str) -> Option<&'a Value> {
    cards.iter().find(|card| {
        card["name"].as_str().is_some()
            && bt_address(card).is_some_and(|value| value.eq_ignore_ascii_case(address))
    })
}

pub async fn snapshot(extended: bool, controls: bool) -> Value {
    let (udev, bluetooth, cards) = tokio::join!(
        udev_inventory(),
        timeout(Duration::from_secs(3), read_bluetooth()),
        cards(),
    );
    let mut devices = Vec::new();
    let cards = cards.unwrap_or_default();
    for device in bluetooth.ok().and_then(Result::ok).unwrap_or_default() {
        if !extended && (!device.connected || device.row.kind == "bluetooth")
            || extended && !exposed(&device).await
        {
            continue;
        }
        let mut row = device.row;
        if extended {
            row.connected = Some(device.connected);
            row.paired = Some(device.paired);
            row.link_control = Some(controls && device.available);
        }
        if device.connected && row.kind == "audio" {
            if let Some(card) = bluetooth_card(&cards, &device.address) {
                if let Some(active) = card["active_profile"].as_str() {
                    row.mode = profile_mode(active, &card["profiles"][active]);
                }
                if controls {
                    row.modes = MODES
                        .iter()
                        .copied()
                        .filter(|mode| available_profile(card, mode).is_some())
                        .collect();
                }
            }
        }
        devices.push(row);
    }
    let partial = udev.is_err();
    devices.extend(wired_and_input(&udev.unwrap_or_default()));
    for card in &cards {
        let Some(name) = card["name"].as_str() else {
            continue;
        };
        if name.starts_with("bluez_card.") || card["properties"]["device.bus"] == "usb" {
            continue;
        }
        if let Some(ports) = card["ports"].as_object() {
            for (key, port) in ports {
                if port["availability"] == "available"
                    && !key.contains("input")
                    && (matches!(port["type"].as_str(), Some("Headphones" | "Headset"))
                        || key.contains("headphone"))
                {
                    devices.push(peripheral(
                        "audio",
                        "wired",
                        &format!("{name}/{key}"),
                        port["description"].as_str().unwrap_or("Wired headphones"),
                    ));
                }
            }
        }
    }
    // Prefer the BlueZ alias over the kernel input name when both report the same device.
    let mut ids = std::collections::HashSet::new();
    devices.retain(|device| ids.insert(device.id.clone()));
    devices.sort_by(|a, b| {
        (a.connected == Some(false), &a.kind, &a.name, &a.id).cmp(&(
            b.connected == Some(false),
            &b.kind,
            &b.name,
            &b.id,
        ))
    });
    devices.truncate(MAX_DEVICES);
    let hostname = tokio::fs::read_to_string("/proc/sys/kernel/hostname")
        .await
        .unwrap_or_default();
    json!({"name": clean_name(&hostname, "Laptop"), "devices": devices, "partial": partial,
        "control": extended && controls, "scan": extended && controls})
}

pub async fn control(action: &str, data: &Value) -> Result<()> {
    unity_plugins::peripherals::Feature.command(action, data)?;
    let _guard = BLUETOOTH_CONTROL
        .try_lock()
        .context("Another laptop Bluetooth action is in progress")?;
    match action {
        "bluetooth_scan" => scan_bluetooth().await,
        "bluetooth_connect" | "bluetooth_disconnect" => {
            set_connection(data["id"].as_str().unwrap(), action == "bluetooth_connect").await
        }
        "headset_mode" => {
            set_headset_mode(data["id"].as_str().unwrap(), data["mode"].as_str().unwrap()).await
        }
        _ => anyhow::bail!("Unsupported laptop Bluetooth action"),
    }
}

async fn set_connection(id: &str, connect: bool) -> Result<()> {
    let bus = timeout(Duration::from_secs(3), zbus::Connection::system()).await??;
    let objects = timeout(Duration::from_secs(3), bluez_objects(&bus)).await??;
    let device = bluetooth_devices(&objects)
        .into_iter()
        .find(|device| device.row.id == id)
        .context("Bluetooth device is no longer available on the laptop")?;
    ensure!(
        exposed(&device).await && device.available,
        "Bluetooth device is unavailable. Refresh or scan again."
    );
    if device.connected == connect {
        return Ok(());
    }
    let proxy = zbus::Proxy::new(&bus, "org.bluez", device.path, "org.bluez.Device1").await?;
    if connect && !device.paired {
        timeout(Duration::from_secs(28), proxy.call::<_, _, ()>("Pair", &()))
            .await
            .context("Pairing timed out. Check the laptop’s Bluetooth pairing prompt.")??;
    }
    let method = if connect { "Connect" } else { "Disconnect" };
    let result = timeout(Duration::from_secs(10), proxy.call::<_, _, ()>(method, &()))
        .await
        .context("Bluetooth connection change timed out. Refresh to check its state.")?;
    if let Err(error) = result {
        if !matches!(&error, zbus::Error::MethodError(name, _, _) if
            (connect && name.as_str() == "org.bluez.Error.AlreadyConnected") ||
            (!connect && name.as_str() == "org.bluez.Error.NotConnected"))
        {
            return Err(error.into());
        }
    }
    Ok(())
}

async fn set_headset_mode(id: &str, mode: &str) -> Result<()> {
    let (devices, cards) = tokio::join!(timeout(Duration::from_secs(3), read_bluetooth()), cards());
    let device = devices??
        .into_iter()
        .find(|device| device.row.id == id && device.row.kind == "audio" && device.connected)
        .context("This Bluetooth headset is no longer connected")?;
    let cards = cards?;
    let card = bluetooth_card(&cards, &device.address)
        .context("This headset has no desktop audio card")?;
    let profile = available_profile(card, mode).context("This headset mode is unavailable")?;
    if card["active_profile"] != profile {
        pactl(&["set-card-profile", card["name"].as_str().unwrap(), profile]).await?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inventories_usb_accessories_and_ignores_internal_hardware() {
        let db = [
            "E: DEVPATH=/devices/usb1/1-2\nE: DEVTYPE=usb_device\nE: ID_MODEL=Desk_Camera",
            "E: DEVPATH=/devices/usb1/1-2/1-2:1.0/video0\nE: SUBSYSTEM=video4linux\nE: ID_V4L_CAPABILITIES=:capture:",
            "E: DEVPATH=/devices/usb1/1-2/1-2:1.0/video1\nE: SUBSYSTEM=video4linux\nE: ID_V4L_CAPABILITIES=:metadata:",
            "E: DEVPATH=/devices/usb1/1-3\nE: DEVTYPE=usb_device\nE: ID_MODEL=USB_Receiver",
            "E: DEVPATH=/devices/usb1/1-3/input0/event2\nE: DEVNAME=/dev/input/event2\nE: SUBSYSTEM=input\nE: ID_INPUT_KEYBOARD=1",
            "E: DEVPATH=/devices/usb1/1-3/input1/event3\nE: DEVNAME=/dev/input/event3\nE: SUBSYSTEM=input\nE: ID_INPUT_MOUSE=1",
            "E: DEVPATH=/devices/usb1/1-3/input2/event4\nE: DEVNAME=/dev/input/event4\nE: SUBSYSTEM=input\nE: ID_INPUT_MOUSE=1\nE: ID_INTEGRATION=internal",
            "E: DEVPATH=/devices/usb1/1-4\nE: DEVTYPE=usb_device\nE: ID_MODEL=USB_Stick",
            "E: DEVPATH=/devices/usb1/1-4/block/sda\nE: SUBSYSTEM=block\nE: DEVTYPE=disk",
            "E: DEVPATH=/devices/usb1/1-4/block/sda/sda1\nE: SUBSYSTEM=block\nE: DEVTYPE=partition",
            "E: DEVPATH=/devices/usb1/1-5\nE: DEVTYPE=usb_device\nE: ID_MODEL=USB_Headphones",
            "E: DEVPATH=/devices/usb1/1-5/sound/card0/pcmC0D0p\nE: SUBSYSTEM=sound",
        ].join("\n\n");
        let mut devices = wired_and_input(&db);
        devices.sort_by_key(|device| device.kind);
        assert!(devices.iter().all(|device| device.transport == "usb"));
        assert_eq!(
            devices
                .iter()
                .map(|device| (device.kind, device.name.as_str()))
                .collect::<Vec<_>>(),
            [
                ("audio", "USB Headphones"),
                ("keyboard", "USB Receiver"),
                ("mouse", "USB Receiver"),
                ("storage", "USB Stick"),
                ("webcam", "Desk Camera")
            ]
        );
    }

    #[test]
    fn headset_modes_preserve_the_current_codec_and_skip_unavailable_profiles() {
        let card = json!({"active_profile":"a2dp-sink-sbc", "profiles":{
            "a2dp-sink-sbc":{"available":true,"priority":10},
            "a2dp-sink-aac":{"available":true,"priority":20},
            "headset-head-unit":{"available":false,"priority":20},
            "headset_head_unit_msbc":{"available":true,"priority":10},
            "off":{"available":true}
        }});
        assert_eq!(available_profile(&card, "media"), Some("a2dp-sink-sbc"));
        assert_eq!(
            available_profile(&card, "calls"),
            Some("headset_head_unit_msbc")
        );
        assert_eq!(available_profile(&card, "off"), Some("off"));
        assert_eq!(available_profile(&card, "media_calls"), None);
    }
}
