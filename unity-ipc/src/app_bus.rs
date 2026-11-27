use super::{sender, Access, Error};
use std::{collections::BTreeMap, sync::Arc, time::Duration};
use tokio::{sync::oneshot, time::timeout};
use uuid::Uuid;
use zbus::{interface, message::Header, names::WellKnownName, object_server::SignalEmitter};

pub(super) const PATH: &str = "/org/unityconnect/Apps";
pub(super) const SCOPE: &str = "apps";
const INTERFACE: &str = "org.unityconnect.AppBus1";
const MAX_PAYLOAD: usize = 16 * 1024;
const MAX_INBOX: usize = 16;
const MAX_COMMANDS: usize = 64;
const COMMAND_TIMEOUT: Duration = Duration::from_secs(10);

pub(super) fn validate_app_id(id: &str) -> Result<(), Error> {
    if id.len() > 128 || WellKnownName::try_from(id).is_err() {
        return Err(Error::InvalidArgument(
            "Use a reverse-DNS app ID of at most 128 bytes".into(),
        ));
    }
    Ok(())
}

fn validate_payload(payload_json: &str) -> Result<(), Error> {
    if payload_json.len() > MAX_PAYLOAD {
        return Err(Error::InvalidArgument("App payload exceeds 16 KiB".into()));
    }
    serde_json::from_str::<serde_json::Value>(payload_json)
        .map_err(|_| Error::InvalidArgument("App payload must be valid JSON".into()))?;
    Ok(())
}

fn validate_message(target: &str, name: &str, payload_json: &str) -> Result<(), Error> {
    validate_app_id(target)?;
    if name.is_empty()
        || name.len() > 64
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b'-'))
    {
        return Err(Error::InvalidArgument(
            "Invalid topic or command name".into(),
        ));
    }
    validate_payload(payload_json)
}

// (sender_app, name, payload_json, request_id), with an empty ID for info messages.
type Message = (String, String, String, String);
type Reply = (bool, String);

struct Delivery {
    origin: String,
    origin_app: String,
    name: String,
    payload_json: String,
    request_id: String,
}

struct Endpoint {
    id: String,
    inbox: Vec<Delivery>,
}

struct Command {
    origin: String,
    recipient: String,
    reply: oneshot::Sender<Reply>,
}

#[derive(Default)]
pub(super) struct Apps {
    endpoints: BTreeMap<String, Endpoint>,
    commands: BTreeMap<String, Command>,
}

impl Apps {
    pub(super) fn remove(&mut self, connection: &str) {
        if self.endpoints.remove(connection).is_some() {
            self.commands.retain(|_, command| {
                command.origin != connection && command.recipient != connection
            });
            for endpoint in self.endpoints.values_mut() {
                endpoint.inbox.retain(|item| item.origin != connection);
            }
        }
    }

    fn require(&mut self, connection: &str) -> Result<&mut Endpoint, Error> {
        self.endpoints.get_mut(connection).ok_or_else(|| {
            Error::NotAuthorized("Register this connection with an approved apps grant".into())
        })
    }

    fn enqueue(
        &mut self,
        origin: &str,
        target: &str,
        name: &str,
        payload_json: &str,
        request_id: &str,
    ) -> Result<(String, bool), Error> {
        let origin_app = self.require(origin)?.id.clone();
        let (recipient, endpoint) = self
            .endpoints
            .iter_mut()
            .find(|(_, endpoint)| endpoint.id == target)
            .ok_or_else(|| Error::Disconnected("Target app is offline".into()))?;
        if endpoint.inbox.len() >= MAX_INBOX
            || (!request_id.is_empty() && self.commands.len() >= MAX_COMMANDS)
        {
            return Err(Error::Busy("App inbox or command limit reached".into()));
        }
        let wake = endpoint.inbox.is_empty();
        endpoint.inbox.push(Delivery {
            origin: origin.into(),
            origin_app,
            name: name.into(),
            payload_json: payload_json.into(),
            request_id: request_id.into(),
        });
        Ok((recipient.clone(), wake))
    }

    fn take_command(&mut self, request_id: &str) -> Option<Command> {
        let command = self.commands.remove(request_id)?;
        if let Some(endpoint) = self.endpoints.get_mut(&command.recipient) {
            endpoint.inbox.retain(|item| item.request_id != request_id);
        }
        Some(command)
    }
}

pub(super) struct AppBus(pub(super) Arc<Access>);

impl AppBus {
    async fn wake(&self, recipient: &str) {
        // This signal only asks the recipient to drain its inbox.
        let _ = self
            .0
            .bus()
            .emit_signal(Some(recipient), PATH, INTERFACE, "InboxChanged", &())
            .await;
    }
}

#[interface(name = "org.unityconnect.AppBus1")]
impl AppBus {
    async fn register(&self, #[zbus(header)] h: Header<'_>) -> Result<(), Error> {
        let connection = sender(&h)?;
        let mut state = self.0.state.lock().await;
        let id = state.require(&connection, SCOPE)?.name.clone();
        let endpoints = &mut state.apps.endpoints;
        if endpoints.contains_key(&connection) {
            return Ok(());
        }
        if endpoints.values().any(|endpoint| endpoint.id == id) {
            return Err(Error::Busy("App ID is already registered".into()));
        }
        endpoints.insert(
            connection,
            Endpoint {
                id,
                inbox: Vec::new(),
            },
        );
        Ok(())
    }

    async fn unregister(&self, #[zbus(header)] h: Header<'_>) -> Result<(), Error> {
        let connection = sender(&h)?;
        let mut state = self.0.state.lock().await;
        state.require(&connection, SCOPE)?;
        state.apps.remove(&connection);
        Ok(())
    }

    async fn list_apps(&self, #[zbus(header)] h: Header<'_>) -> Result<Vec<String>, Error> {
        let connection = sender(&h)?;
        let mut state = self.0.state.lock().await;
        state.apps.require(&connection)?;
        let mut ids: Vec<_> = state
            .apps
            .endpoints
            .values()
            .map(|app| app.id.clone())
            .collect();
        ids.sort_unstable();
        Ok(ids)
    }

    async fn send_info(
        &self,
        target: &str,
        topic: &str,
        payload_json: &str,
        #[zbus(header)] h: Header<'_>,
    ) -> Result<(), Error> {
        let origin = sender(&h)?;
        validate_message(target, topic, payload_json)?;
        let (recipient, wake) =
            self.0
                .state
                .lock()
                .await
                .apps
                .enqueue(&origin, target, topic, payload_json, "")?;
        if wake {
            self.wake(&recipient).await;
        }
        Ok(())
    }

    #[zbus(out_args("ok", "payload_json"))]
    async fn call(
        &self,
        target: &str,
        command: &str,
        payload_json: &str,
        #[zbus(header)] h: Header<'_>,
    ) -> Result<(bool, String), Error> {
        let origin = sender(&h)?;
        validate_message(target, command, payload_json)?;
        let request_id = Uuid::new_v4().simple().to_string();
        let (reply, response) = oneshot::channel();
        let (recipient, wake) = {
            let mut state = self.0.state.lock().await;
            let (recipient, wake) =
                state
                    .apps
                    .enqueue(&origin, target, command, payload_json, &request_id)?;
            state.apps.commands.insert(
                request_id.clone(),
                Command {
                    origin,
                    recipient: recipient.clone(),
                    reply,
                },
            );
            (recipient, wake)
        };
        match timeout(COMMAND_TIMEOUT, async {
            if wake {
                self.wake(&recipient).await;
            }
            response.await
        })
        .await
        {
            Ok(Ok(result)) => Ok(result),
            Ok(Err(_)) => Err(Error::Disconnected(
                "An app disconnected or lost access".into(),
            )),
            Err(_) => {
                self.0.state.lock().await.apps.take_command(&request_id);
                Err(Error::TimedOut(
                    "App did not reply within 10 seconds".into(),
                ))
            }
        }
    }

    async fn receive(&self, #[zbus(header)] h: Header<'_>) -> Result<Vec<Message>, Error> {
        let connection = sender(&h)?;
        let mut state = self.0.state.lock().await;
        Ok(state
            .apps
            .require(&connection)?
            .inbox
            .drain(..)
            .map(|item| {
                (
                    item.origin_app,
                    item.name,
                    item.payload_json,
                    item.request_id,
                )
            })
            .collect())
    }

    async fn reply(
        &self,
        request_id: &str,
        ok: bool,
        payload_json: &str,
        #[zbus(header)] h: Header<'_>,
    ) -> Result<(), Error> {
        let connection = sender(&h)?;
        validate_payload(payload_json)?;
        let mut state = self.0.state.lock().await;
        let apps = &mut state.apps;
        apps.require(&connection)?;
        if apps
            .commands
            .get(request_id)
            .is_some_and(|pending| pending.recipient != connection)
        {
            return Err(Error::NotAuthorized(
                "Only the command recipient can reply".into(),
            ));
        }
        let command = apps
            .take_command(request_id)
            .ok_or_else(|| Error::InvalidArgument("Unknown or expired app command".into()))?;
        command
            .reply
            .send((ok, payload_json.into()))
            .map_err(|_| Error::Disconnected("Command caller is no longer waiting".into()))
    }

    #[zbus(signal)]
    async fn inbox_changed(emitter: &SignalEmitter<'_>) -> zbus::Result<()>;
}
