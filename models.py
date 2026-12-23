from typing import Any, Literal

from pydantic import BaseModel, Field


class TabRequest(BaseModel):
    server: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=80)
    port: int = Field(ge=1, le=65535)
    path: str = "/"
    ip: str | None = None
    protocol: str = "http"


class RemoteRequest(BaseModel):
    action: Literal["add", "remove", "remove_kill"] = "add"
    name: str = Field(min_length=1, max_length=80)
    display: str | None = None
    ip: str | None = None
    base: str | None = "netochka"
    position: Literal["top", "bottom"] | None = None
    terminal_session: str | None = None


class ReorderRequest(BaseModel):
    order: list[str]


class TmuxKillRequest(BaseModel):
    host: str
    session: str = Field(min_length=1, max_length=120)
    port: int = Field(default=7000, ge=1, le=65535)


class TmuxEnsureRequest(BaseModel):
    """Idempotently create a tmux session, via byobu-tmux when available."""
    session: str = Field(min_length=1, max_length=120)
    cwd: str | None = None


class TmuxEnsureProxyRequest(TmuxEnsureRequest):
    host: str
    port: int = Field(default=7000, ge=1, le=65535)


class ClaudeAttachRequest(BaseModel):
    session_id: str = Field(min_length=36, max_length=36)


class ClaudePinRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    pinned: bool


class ClaudePriorityRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    priority: Literal["P0", "P1", "P2"] | None = None


class TmuxSelectWindowRequest(BaseModel):
    session: str = Field(min_length=1, max_length=120)
    window: str = Field(min_length=2, max_length=20)


class TmuxSendKeysRequest(BaseModel):
    host: str
    session: str = Field(min_length=1, max_length=120)
    key: str = Field(min_length=1, max_length=20)
    port: int = Field(default=7000, ge=1, le=65535)


class SessionsPutRequest(BaseModel):
    sessions: list[dict[str, Any]]
    base_version: str | None = None


class SessionTabUpsertRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    tab_id: str | None = Field(default=None, min_length=1, max_length=120)
    service: str | None = Field(default=None, min_length=1, max_length=80)
    port: int | None = Field(default=None, ge=1, le=65535)
    path: str = "/"
    protocol: str = "http"
    machine_name: str | None = Field(default=None, min_length=1, max_length=120)
    machine_host: str | None = Field(default=None, min_length=1, max_length=255)
    activate: bool = False
    ephemeral: bool = False
    # True: show an "Open in New Tab" card instead of an iframe (for pages that refuse
    # to be framed). None keeps the tab's current setting on update.
    new_tab: bool | None = None


class SessionTabDeleteRequest(BaseModel):
    tab_id: str | None = Field(default=None, min_length=1, max_length=120)
    label: str | None = Field(default=None, min_length=1, max_length=120)


class AgentStartRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    command: str = Field(min_length=1, max_length=4000)
    cwd: str | None = Field(default=None, min_length=1, max_length=2000)
    tmux_session: str | None = Field(default=None, min_length=1, max_length=120)
    session_name: str | None = Field(default=None, min_length=1, max_length=120)
    machine_host: str | None = Field(default=None, min_length=1, max_length=255)


class AgentStopRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class AgentStartProxyRequest(AgentStartRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class AgentStopProxyRequest(AgentStopRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class RemoteUpdateRequest(BaseModel):
    branch: str = Field(default="main", min_length=1, max_length=120)


class RemoteUpdateProxyRequest(RemoteUpdateRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class UpdateAllRemotesRequest(RemoteUpdateRequest):
    machines: list[str] | None = None


class RemoteGitCheckProxyRequest(BaseModel):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)
    branch: str = Field(default="main", min_length=1, max_length=120)


class SandboxCreateRequest(BaseModel):
    repo_url: str = ""
    local_path: str = ""
    branch: str = Field(default="main", min_length=1, max_length=200)
    auth_path: str = ""
    image: str = "claude-sandbox:latest"


class SandboxCreateProxyRequest(SandboxCreateRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class SandboxStopRequest(BaseModel):
    container_id: str = Field(min_length=1)


class SandboxStopProxyRequest(SandboxStopRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class SandboxCloneRequest(BaseModel):
    container_id: str = Field(min_length=1)
    new_branch: str = Field(min_length=1, max_length=200)


class SandboxCloneProxyRequest(SandboxCloneRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class SandboxBranchRequest(BaseModel):
    container_id: str = Field(min_length=1)
    new_branch: str = Field(min_length=1, max_length=200)


class SandboxBranchProxyRequest(SandboxBranchRequest):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)


class ServiceStopRequest(BaseModel):
    port: int = Field(ge=1, le=65535)


class ServiceStopProxyRequest(BaseModel):
    host: str
    hub_port: int = Field(default=7000, ge=1, le=65535)
    port: int = Field(ge=1, le=65535)


Priority = Literal["P0", "P1", "P2"]


class ClaudeLaunchRequest(BaseModel):
    """Runtime: open a window in a tmux session running claude with a prompt."""
    tmux_session: str = Field(min_length=1, max_length=120)
    folder: str = Field(min_length=1, max_length=2000)
    prompt: str = Field(min_length=1, max_length=100_000)
    session_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    label: str = Field(default="claude", min_length=1, max_length=60)
    name: str | None = Field(default=None, max_length=60)  # Claude session name (claude --name)
    autonomous: bool = False


class ClaudeStartRequest(BaseModel):
    """Control: start a Claude task now in a workspace (the Sessions view's Start)."""
    workspace: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=100_000)
    name: str | None = Field(default=None, max_length=60)  # session + byobu tab name
    folder: str | None = Field(default=None, max_length=2000)
    priority: Priority | None = None
    autonomous: bool = False
    task_id: str | None = Field(default=None, max_length=40)  # a queued task this runs


class ClaudeSendRequest(BaseModel):
    """Control: type a prompt into a running Claude session (the Sessions view's Send to)."""
    session_id: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=100_000)
    task_id: str | None = Field(default=None, max_length=40)  # a queued task this runs


class ProcRef(BaseModel):
    pid: int = Field(ge=1)
    proc_start: str | None = Field(default=None, max_length=40)


class ClaudeAliveRequest(BaseModel):
    procs: list[ProcRef] = Field(max_length=500)


class QueueAddRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=100_000)
    name: str | None = Field(default=None, max_length=60)
    machine: str | None = Field(default=None, max_length=255)  # default: the caller's machine
    workspace: str | None = Field(default=None, max_length=120)
    folder: str | None = Field(default=None, max_length=2000)
    priority: Priority | None = None
    autonomous: bool = False
    created_by: str | None = Field(default=None, max_length=200)


class QueueNextRequest(BaseModel):
    machine: str | None = Field(default=None, max_length=255)  # default: the caller's machine
    workspace: str | None = Field(default=None, max_length=120)
    folder: str | None = Field(default=None, max_length=2000)
    pid: int | None = Field(default=None, ge=1)
    proc_start: str | None = Field(default=None, max_length=40)
    session_id: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=200)


class QueueNoteRequest(BaseModel):
    note: str | None = Field(default=None, max_length=4000)


class QueueUpdateRequest(BaseModel):
    prompt: str | None = Field(default=None, min_length=1, max_length=100_000)
    name: str | None = Field(default=None, max_length=60)
    machine: str | None = Field(default=None, min_length=1, max_length=255)
    workspace: str | None = Field(default=None, max_length=120)
    folder: str | None = Field(default=None, max_length=2000)
    priority: Priority | None = None
    autonomous: bool | None = None
    stuck: bool | None = None
