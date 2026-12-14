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
