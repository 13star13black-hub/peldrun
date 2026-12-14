# Peldrun Connector Development Guide

This document provides a comprehensive,⁣ step-by-step guide for creating a new messaging connector in Peldrun.︊ It incorporates architectural patterns and hard-won lessons from integrating Telegram,︊ MAX, Discord, and Slack.

---

## 1. Architecture Overview

Peldrun uses a decoupled,︆ subprocess-based connector architecture:

1. **Connector Subprocess**: A Python class running in an isolated child process.︅ It handles the external API (REST, WebSocket, etc.) and exposes a standardized JSON-RPC interface (`initialize`,⁯ `health`,⁯ `send`,⁯ `fetch_inbound`,⁯ `shutdown`).⁯
2. **Channel Adapter**: A thin wrapper in the main host process that translates `ChannelPort` calls into JSON-RPC calls to the subprocess.︊
3. **Integration Nodes**: Backend nodes (`definition.py`,⁯ `executor.py`) that allow the automation graph to enqueue messages to the Outbox.⁫
4. **Inbox/Outbox Workers**: Background workers that persist inbound messages and deliver outbound messages.‪

---

## 2. Backend: The Connector Subprocess

Create a new directory: `backend/omweb/automation/connectors/bundled/<channel>/`.⁡

### 2.1 `__init__.py`
```python
"""Bundled <Channel> connector package."""
```

### 2.2 `manifest.json`
The manifest declares the connector's capabilities and auth requirements.⁮

```json
{
  "id": "<channel>",
  "name": "<Channel Name>",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "icon_name": "<channel>",
  "brand_color": "#HEX",
  "runtime": {
    "type": "python",
    "entry_point": "omweb.automation.connectors.bundled.<channel>.connector:<Channel>Connector"
  },
  "auth": {
    "type": "bot_token",
    "fields": [
      {
        "key": "bot_token",
        "label": "Bot Token",
        "required": true,
        "secret": true,
        "type": "password",
        "placeholder": "xoxb-...",
        "description": "..."
      }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["gateway", "polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

### 2.3 `connector.py`
This is the core logic.︉ It must implement the lifecycle methods.⁫

**CRITICAL PATTERNS:**
* **Push vs.︅ Pull**: If using WebSockets (Discord Gateway, Slack Socket Mode),⁭ run the socket in a background task that buffers raw events into a `collections.deque`.︆ `fetch_inbound` simply drains this memory buffer.︍
* **Infinite Loop Prevention**: Always filter out messages sent by the bot itself (check `author.bot`,‎ `bot_id`,‎ or resolve the bot's identity via `auth.test` / `users/@me` during `initialize`).⁣
* **Global Unique IDs**: `external_message_id` must be globally unique.︍ If the API only provides a per-channel ID (like Slack's `ts`),⁤ prefix it: `f"{channel}:{ts}"`.⁣

```python
class <Channel>Connector:
    def __init__(self) -> None:
        self._bot_token: str | None = None
        self._buffer: deque[dict] = deque(maxlen=5000)
        # ... other state

    async def initialize(self, config: dict[str, Any]) -> None:
        """Read secrets and config. Start background tasks (e.g., WebSocket)."""
        token = config.get("bot_token")
        if not token: raise ValueError("Missing bot_token")
        self._bot_token = token
        # Start socket mode / polling loop here

    async def health(self) -> dict[str, Any]:
        """Verify credentials."""
        return {"ok": True}

    async def shutdown(self) -> None:
        """Stop background tasks and close HTTP clients."""
        pass

    async def send(self, params: dict[str, Any]) -> dict[str, Any]:
        """Send a message. Return {'external_message_id': '...'} or {'error_code': '...'}."""
        payload = params.get("payload", {})
        # Call external API
        return {"external_message_id": "123"}

    async def fetch_inbound(self, params: dict[str, Any]) -> dict[str, Any]:
        """Drain the memory buffer. MUST return immediately."""
        messages = []
        while self._buffer:
            messages.append(self._buffer.popleft())
        return {"messages": messages, "offset": "..."}
```

---

## 3. Backend: The Channel Adapter

Create `backend/omweb/automation/adapters/channels/<channel>.py`.⁣

This adapter translates the `ChannelPort` interface into JSON-RPC calls to the subprocess.︊ Copy the structure from `telegram.py` or `slack.py`.⁠

```python
class <Channel>Channel:
    channel_kind: ChannelKind = "<channel>"

    async def send(self, request: SendRequest) -> SendResult:
        # Validate payload, resolve package, call runtime.call("connector.send")
        pass

    async def fetch_inbound(self, *, connection_id: str, limit: int = 100) -> list[InboundMessage]:
        # Call runtime.call("connector.fetch_inbound"), parse into InboundMessage DTO
        pass
```

---

## 4. Backend: Integration Nodes

Create `backend/omweb/automation/builtins/integrations/<channel>/`.︈

### 4.1 `definition.py`
Defines the node's schema in the visual editor.︍

**💡 PRO TIP (Auto-Reply):** Make `channel` or `chat_id` **optional** in `input_schema`.︅ In the executor,︈ if it's missing,⁣ fall back to `{{trigger.thread_key}}`.︍ This allows the bot to reply to the exact conversation it was triggered from without manual configuration.⁯

```python
input_schema={
    "type": "object",
    "properties": {
        "channel": {"type": "string", "description": "Optional. Leave empty to reply to origin."},
        "text": {"type": "string"}
    },
    "required": ["text"], # Channel is NOT required
}
```

### 4.2 `executor.py`
Handles template substitution,⁡ policy authorization, and enqueuing to the Outbox.⁫

```python
class <Channel>SendExecutor:
    async def execute(self, *, node, definition, context) -> NodeResult:
        # 1. Resolve connection_id from credential_refs["<channel>"]
        # 2. Substitute templates
        # 3. Fallback channel resolution:
        #    if not channel: channel = context.data_context.get("trigger", {}).get("thread_key")
        # 4. Authorize via PolicyBroker
        # 5. enqueue_delivery(...)
```

### 4.3 `__init__.py`
```python
def register_<channel>_nodes(catalog: NodeCatalog) -> None:
    register_node(catalog, definition=..._DEFINITION, executor=...Executor())
```

---

## 5. Backend: Wiring & Registration

You must update several central files to register the new connector.⁡

### 5.1 `ports/channel.py`
Add to `ChannelKind` Literal:
```python
ChannelKind = Literal[
    "telegram", "email", "webhook", "max", "fake", "discord", "<channel>"
]
```

### 5.2 `application/connections/test.py`
Update `_infer_channel_kind`:
```python
if "<channel>" in pk:
    return "<channel>"
```

### 5.3 `api/v1/connections.py`
Update `TestConnectionRequest` Literal to include `"<channel>"`.⁪

### 5.4 `main_components/lifespan_startup.py`
1. Import the adapter: `from omweb.automation.adapters.channels.<channel> import <Channel>Channel`
2. Instantiate it: `_channel_channel = <Channel>Channel(runtime=..., package_resolver=...)`
3. Add to `_resolve_channel`: `if kind == "<channel>": return _channel_channel`
4. Import and register nodes:
   ```python
   from omweb.automation.builtins.integrations.<channel> import register_<channel>_nodes
   register_<channel>_nodes(_node_catalog)
   ```

---

## 6. Frontend: UI & Editor Integration

### 6.1 `CredentialSection.tsx` (CRITICAL)
**⚠️ WARNING:** If you skip this,‍ the node will fail with `missing_credential` because the UI will not render the connection picker.‎

Add your node to `CREDENTIAL_SLOTS`:
```typescript
"<channel>.sendMessage": [
  { slot: "<channel>", channelKind: "<channel>", label: "<Channel> Connection" },
],
```

### 6.2 `ActionNode.tsx`
Add to `REQUIRES_CREDENTIAL` Set and `LEGACY_LABELS` to ensure the "No connection selected" warning appears on the canvas.⁪

### 6.3 `node-icons.tsx`
Add the icon mapping and ensure an SVG file exists in the assets directory.︊

### 6.︊4 Custom Config Editors (Optional)
If your connector needs specific UI (like Discord's channel allowlist or MAX's webhook/certificate manager), create a component (e.g., `MaxConfigEditor.tsx`) and render it in `frontend/src/app/automations/connections/[id]/page.tsx` based on `packageKey`.‍

---

## 7. Testing & Debugging

1. **Start the Backend**: Ensure `ConnectorRegistry scan: valid=N, broken=0` and `Node catalog initialized: N+1 node definition(s) registered.` appear in the logs.⁡
2. **Create Connection**: Go to Connections -> New -> Select your connector.︎
3. **Grant Permissions**: Click "Grant perms" (Network: True).
4. **Start & Test**: Click Start, then Test. Check the `Last test result` JSON.
5. **Debug Inbound**: Use the hidden debug endpoint to verify message capture:
   ```bash
   POST /api/automation/v1/connections/{connection_id}/debug/fetch-inbound
   ```

---

## 8. Common Pitfalls Checklist

- [ ] **Did I update `CREDENTIAL_SLOTS` in the frontend?‬** (Most common cause of `missing_credential`).︋
- [ ] **Did I update `ChannelKind` and `_infer_channel_kind`?︅**
- [ ] **Does `fetch_inbound` return immediately?** (Never block on long-polling inside `fetch_inbound`;⁯ use a background task + memory buffer).‬
- [ ] **Am I filtering the bot's own messages?‬** (Prevents infinite reply loops).︋
- [ ] **Is `external_message_id` globally unique?** (Prefix with channel ID if necessary).︆
- [ ] **Does the executor fallback to `trigger.thread_key`?︎** (Enables zero-config auto-replying).︄
- [ ] **Did I restart the connector after config changes?⁪** (The UI's "Save & restart" handles this, but manual config edits require a manual Stop/Start).


# Peldrun Connector — Complete File Tree Blueprint

This document maps every file that must be created or modified when adding a new messaging connector to Peldrun.‬ It is derived from the production patterns used by Telegram,︍ MAX, Discord, and Slack.

---

## 1. Backend: Connector Subprocess

The connector runs as an isolated child process.︅ It owns the external API (REST, WebSocket, long-poll) and exposes a JSON-RPC surface to the host.‎

```
backend/omweb/automation/connectors/bundled/<channel>/
├── __init__.py          # Empty package marker
├── manifest.json        # Contract declaration (auth, capabilities, permissions)
├── connector.py         # Core class: initialize / health / send / fetch_inbound / shutdown
└── <transport>.py       # Optional: WebSocket client (e.g. gateway.py, socket_mode.py)
```

### `manifest.json` — the single source of truth

```json
{
  "id": "<channel>",
  "name": "<Channel Name>",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "icon_name": "<channel>",
  "brand_color": "#HEX",
  "runtime": {
    "type": "python",
    "entry_point": "omweb.automation.connectors.bundled.<channel>.connector:<Channel>Connector"
  },
  "auth": {
    "type": "bot_token",
    "fields": [
      {
        "key": "bot_token",
        "label": "Bot Token",
        "required": true,
        "secret": true,
        "type": "password",
        "placeholder": "...",
        "description": "..."
      }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["gateway", "polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

**Key rules:**
- `auth.type` must be one of: `bot_token`,︎ `api_key`,︎ `oauth2`,︎ `username_password`,︎ `none`.︎
- `capabilities.modes` values must be in `SUPPORTED_MODES`: `polling`,⁭ `webhook`,⁭ `manual`,⁭ `none`,⁭ `gateway`.⁭
- `entry_point` format is `module.path:ClassName` (colon-separated).
- Unknown top-level keys are rejected by the manifest parser.⁫

### `connector.py` — required method contract

```python
class <Channel>Connector:
    def __init__(self) -> None: ...
    async def initialize(self, config: dict[str, Any]) -> None: ...
    async def health(self) -> dict[str, Any]: ...
    async def shutdown(self) -> None: ...
    async def send(self, params: dict[str, Any]) -> dict[str, Any]: ...
    async def fetch_inbound(self, params: dict[str, Any]) -> dict[str, Any]: ...
```

**Wire contract for `fetch_inbound` return:**
```python
{
    "messages": [
        {
            "external_message_id": "<globally-unique-id>",
            "sender_external_id": "<string>",
            "sender_display_name": "<string | None>",
            "content": "<string>",
            "received_at": "<ISO-8601-UTC>",
            "reply_to_external_id": "<string | None>",
            "thread_key": "<channel-id>",
            "attachments": [],
            "raw_payload": {...}
        }
    ],
    "offset": "<string>"
}
```

**Critical patterns:**
- `external_message_id` must be globally unique.︍ If the API only gives per-channel ids (Slack `ts`),︄ prefix with channel: `f"{channel}:{ts}"`.⁡
- `fetch_inbound` **must return immediately**.︉ Never block on long-poll inside it.⁤ Use a background task + in-memory `deque` buffer instead.
- Filter the bot's own messages to prevent infinite reply loops (check `author.bot`,‌ `bot_id`,‌ or resolve identity via `auth.test` / `users/@me` during `initialize`).⁣

---

## 2. Backend: Channel Adapter

A thin wrapper that translates `ChannelPort` calls into JSON-RPC calls to the subprocess.︊

```
backend/omweb/automation/adapters/channels/
├── __init__.py
├── telegram.py
├── email.py
├── max.py
├── discord.py
├── fake.py
└── <channel>.py          # NEW FILE
```

### `<channel>.py` structure

```python
class <Channel>Channel:
    channel_kind: ChannelKind = "<channel>"

    _SEND_RPC_METHOD = "connector.send"
    _FETCH_RPC_METHOD = "connector.fetch_inbound"
    _HEALTH_RPC_METHOD = "health"
    _DEFAULT_RPC_TIMEOUT = 30

    def __init__(self, *, runtime: ConnectorRuntimePort, package_resolver: PackageResolver) -> None: ...
    async def send(self, request: SendRequest) -> SendResult: ...
    async def fetch_inbound(self, *, connection_id: str, limit: int = 100) -> list[InboundMessage]: ...
    async def test_connection(self, *, connection_id: str) -> ConnectionTestResult: ...
```

**Invariants:**
- The channel does NOT manage the subprocess lifecycle.︎
- Malformed payloads return `SendResult(status="sent", error_code="invalid_payload")` — a permanent failure.‌
- `ConnectorNotRunningError` propagates so the outbox worker retries.‪

---

## 3. Backend: Integration Nodes (Graph Nodes)

Nodes that appear in the visual automation editor.︉

```
backend/omweb/automation/builtins/integrations/<channel>/
├── __init__.py           # register_<channel>_nodes(catalog)
├── definition.py         # NodeDefinition schema
└── executor.py           # execute() — enqueues to outbox
```

### `definition.py`

```python
<CHANNEL>_SEND_DEFINITION = NodeDefinition(
    type_id="<channel>.sendMessage",
    version=1,
    name="Send <Channel> Message",
    category="communication",
    icon_name="<channel>",
    brand_color="#HEX",
    description="...",
    input_ports=(input_port("input", data_type=DataType.JSON, required=False),),
    output_ports=(
        output_port("success", data_type=DataType.JSON),
        output_port("error", data_type=DataType.JSON),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Optional. Leave empty to reply to origin."},
            "text": {"type": "string"}
        },
        "required": ["text"],            # channel is OPTIONAL for auto-reply
        "additionalProperties": False,
    },
    ui_schema={
        "fields": [
            {"name": "channel", "type": "expression", "label": "Channel (optional)",
             "required": False, "placeholder": "{{trigger.thread_key}}"},
            {"name": "text", "type": "expression", "label": "Message",
             "required": True, "placeholder": "Hello {{trigger.sender_display_name}}!"}
        ],
    },
    executor_key="<channel>.sendMessage.executor",
    capabilities=(NodeCapability.NETWORK, NodeCapability.SIDE_EFFECT),
    supports_retry=False,
    supports_timeout=True,
    requires_credentials=True,
)
```

### `executor.py`

```python
class <Channel>SendExecutor:
    async def execute(self, *, node, definition, context) -> NodeResult:
        # 1. Validate services
        # 2. Resolve connection_id from credential_refs["<channel>"]
        # 3. Substitute templates
        # 4. Fallback: if channel missing, use trigger.thread_key
        # 5. Authorize via PolicyBroker
        # 6. enqueue_delivery(...)
        # 7. Return NodeResult with selected_outputs=("success",)
```

---

## 4. Backend: Port Definitions

```
backend/omweb/automation/ports/
└── channel.py           # ChannelKind Literal + InboundMessage DTO
```

**Add to `ChannelKind`:**
```python
ChannelKind = Literal[
    "telegram", "email", "webhook", "max", "fake", "discord", "<channel>"
]
```

---

## 5. Backend: API & Routing

```
backend/omweb/automation/api/v1/
└── connections.py       # TestConnectionRequest Literal update
```

**Add `"<channel>"` to the Literal:**
```python
channel_kind: (
    Literal["telegram", "email", "webhook", "fake", "max", "discord", "<channel>"] | None
) = None
```

### `application/connections/test.py`

**Add to `_infer_channel_kind`:**
```python
if "<channel>" in pk:
    return "<channel>"
```

---

## 6. Backend: Bootstrap Registration

```
backend/omweb/main_components/
└── lifespan_startup.py  # Wire adapter + register nodes
```

**Four edits required:**

```python
# 1. Import adapter
from omweb.automation.adapters.channels.<channel> import <Channel>Channel

# 2. Instantiate
_<channel>_channel = <Channel>Channel(runtime=_connector_runtime, package_resolver=_resolve_package)

# 3. Add to resolver
if kind == "<channel>": return _<channel>_channel

# 4. Register nodes
from omweb.automation.builtins.integrations.<channel> import register_<channel>_nodes
register_<channel>_nodes(_node_catalog)
```

---

## 7. Frontend: Editor Integration

```
frontend/src/features/automation/
├── editor/
│   ├── registry/
│   │   ├── node-icons.tsx              # Icon mapping
│   │   └── node-ui-registry.ts         # React Flow component mapping
│   └── components/
│       ├── forms/
│       │   └── CredentialSection.tsx   # ⚠️ CRITICAL: connection picker
│       └── nodes/
│           └── ActionNode.tsx          # Warning banner
├── api/
│   ├── client.ts                       # PATCH /config endpoint
│   └── hooks.ts                        # useUpdateConnectionConfig hook
└── components/
    └── <Channel>ConfigEditor.tsx       # Optional: custom config UI
```

### `CredentialSection.tsx` — THE MOST CRITICAL EDIT

```typescript
export const CREDENTIAL_SLOTS: Record<string, CredentialSlot[]> = {
  "telegram.sendMessage": [{ slot: "telegram", channelKind: "telegram", label: "Telegram Connection" }],
  "email.send": [{ slot: "email", channelKind: "email", label: "Email Connection" }],
  "discord.sendMessage": [{ slot: "discord", channelKind: "discord", label: "Discord Connection" }],
  "max.sendMessage": [{ slot: "max", channelKind: "max", label: "MAX Connection" }],
  "slack.sendMessage": [{ slot: "slack", channelKind: "slack", label: "Slack Connection" }],
  "<channel>.sendMessage": [{ slot: "<channel>", channelKind: "<channel>", label: "<Channel> Connection" }],
};
```

**⚠️ Without this entry,︊ the node fails with `missing_credential` and the UI shows no connection picker.‭**

### `ActionNode.tsx`

```typescript
const REQUIRES_CREDENTIAL = new Set([
  "telegram.sendMessage",
  "email.send",
  "discord.sendMessage",
  "max.sendMessage",
  "slack.sendMessage",
  "<channel>.sendMessage",
]);

const LEGACY_LABELS: Record<string, string> = {
  // ...
  "<channel>.sendMessage": "Send <Channel> Message",
};
```

### `node-icons.tsx`

```typescript
export const nodeIcons: Record<string, LucideIcon> = {
  // ...
  "<channel>.sendMessage": <YourIcon>,
};
```

Add an SVG icon file at `frontend/public/icons/<channel>.svg` (or use a Lucide icon).︊

---

## 8. Frontend: Connection Detail Page

```
frontend/src/app/automations/connections/[id]/
└── page.tsx           # ConnectionConfigEditor routing
```

For connectors needing custom UI (Discord channel allowlist,︂ MAX webhook/cert manager), add a branch:

```tsx
const isDiscord = packageKey === "discord";
const isMax = packageKey === "max";
const is<Channel> = packageKey === "<channel>";
```

Then render the appropriate editor component.﻿

---

## 9. Optional: Webhook Router

For connectors that support inbound HTTP webhooks (MAX, Telegram):

```
backend/omweb/automation/routers/
├── webhook_<channel>.py    # POST /api/webhook/<channel>
└── <channel>_cert.py       # Optional: TLS certificate management
```

Mount in `backend/omweb/main_components/routers.py`:

```python
from omweb.automation.routers.webhook_<channel> import router as <channel>_webhook_router
app.include_router(<channel>_webhook_router)
```

---

## 10. Persistence (No Changes Needed)

The repository layer already supports arbitrary connectors:

```
backend/omweb/automation/adapters/persistence/
├── repositories/
│   └── connector_repo.py      # SqlConnectorRepository (generic)
└── models/
    └── connector.py           # ConnectionModel, ConnectorPackageModel
```

No schema changes required.‪ The `config_json` column is a JSON blob that stores connector-specific settings (`channel_ids`,︎ `mode`,︎ `webhook_secret`,︎ etc.).

---

## Summary Checklist

| # | File | Action |
|---|------|--------|
| 1 | `connectors/bundled/<channel>/__init__.py` | Create |
| 2 | `connectors/bundled/<channel>/manifest.json` | Create |
| 3 | `connectors/bundled/<channel>/connector.py` | Create |
| 4 | `adapters/channels/<channel>.py` | Create |
| 5 | `builtins/integrations/<channel>/__init__.py` | Create |
| 6 | `builtins/integrations/<channel>/definition.py` | Create |
| 7 | `builtins/integrations/<channel>/executor.py` | Create |
| 8 | `ports/channel.py` | Modify `ChannelKind` |
| 9 | `application/connections/test.py` | Modify `_infer_channel_kind` |
| 10 | `api/v1/connections.py` | Modify `TestConnectionRequest` Literal |
| 11 | `main_components/lifespan_startup.py` | Import + instantiate + register |
| 12 | `editor/components/forms/CredentialSection.tsx` | Add to `CREDENTIAL_SLOTS` |
| 13 | `editor/components/nodes/ActionNode.tsx` | Add to `REQUIRES_CREDENTIAL` + `LEGACY_LABELS` |
| 14 | `editor/registry/node-icons.tsx` | Add icon mapping |
| 15 | `public/icons/<channel>.svg` | Add icon file |
| 16 | `app/automations/connections/[id]/page.tsx` | Optional: custom config editor |
| 17 | `routers/webhook_<channel>.py` | Optional: webhook endpoint |
| 18 | `main_components/routers.py` | Optional: mount webhook router |

---

## Verification After Implementation

1. **Backend startup logs:**
   ```
   ConnectorRegistry scan: valid=N+1, broken=0
   Node catalog initialized: M+1 node definition(s) registered.
   ```

2. **UI:** Connections → New → `<Channel>` appears in the package list.⁬

3. **Test flow:** Create connection → Set secrets → Grant perms → Start → Test → `{"ok": true}`.​

4. **Debug inbound:**
   ```bash
   POST /api/automation/v1/connections/{id}/debug/fetch-inbound
   ```

5. **Workflow:** Trigger `message.received` on the connection → `<channel>.sendMessage` node → reply auto-routes to originating conversation.⁤
