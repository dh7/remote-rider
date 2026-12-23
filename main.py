import json
import os
import re
import shutil
import socket
from typing import Any
from urllib.parse import quote
from urllib.parse import unquote as _url_unquote
from urllib.request import Request as UrlRequest
from urllib.request import urlopen

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import time as _time
import uuid as _uuid

import queue_store as _queue
from claude_sessions import _workspace_tmux as _claude_workspace_tmux
from claude_sessions import attach_window as _attach_claude_window
from claude_sessions import default_folder as _claude_default_folder
from claude_sessions import launch_window as _claude_launch_window
from claude_sessions import list_dirs as _list_dirs
from claude_sessions import procs_alive as _procs_alive
from claude_sessions import list_sessions as _list_claude_sessions
from claude_sessions import load_pins as _load_claude_pins
from claude_sessions import load_priorities as _load_claude_priorities
from claude_sessions import set_pin as _set_claude_pin
from claude_sessions import select_window as _select_tmux_window
from claude_sessions import send_to_pane as _send_to_pane
from claude_sessions import set_priority as _set_claude_priority
from forwarded import ForwardedMiddleware, via_gateway

from config import (
    HERE,
    SERVERS_LOCK,
    SESSIONS_LOCK,
    _normalize_path,
    _normalize_protocol,
    _run_mode,
    _control_api_enabled,
    _runtime_api_enabled,
    _require_control_api,
    _require_runtime_api,
)
from host_utils import _is_local_host, _is_local_server, _normalize_host, _probe_panel_port
from models import (
    ClaudeAliveRequest,
    ClaudeLaunchRequest,
    ClaudeSendRequest,
    ClaudeStartRequest,
    QueueAddRequest,
    QueueNextRequest,
    QueueNoteRequest,
    QueueUpdateRequest,
    AgentStartProxyRequest,
    AgentStartRequest,
    AgentStopProxyRequest,
    AgentStopRequest,
    RemoteGitCheckProxyRequest,
    RemoteRequest,
    RemoteUpdateProxyRequest,
    RemoteUpdateRequest,
    ReorderRequest,
    SandboxBranchProxyRequest,
    SandboxBranchRequest,
    SandboxCloneProxyRequest,
    SandboxCloneRequest,
    SandboxCreateProxyRequest,
    SandboxCreateRequest,
    SandboxStopProxyRequest,
    SandboxStopRequest,
    ServiceStopProxyRequest,
    ServiceStopRequest,
    SessionsPutRequest,
    SessionTabDeleteRequest,
    SessionTabUpsertRequest,
    TabRequest,
    TmuxEnsureProxyRequest,
    TmuxEnsureRequest,
    TmuxKillRequest,
    ClaudeAttachRequest,
    ClaudePinRequest,
    ClaudePriorityRequest,
    TmuxSelectWindowRequest,
    TmuxSendKeysRequest,
    UpdateAllRemotesRequest,
)
from services import (
    _fetch_remote_services,
    _kill_remote_service,
    _kill_service_by_port,
    _local_services_snapshot,
)
from storage import (
    _apply_port_overrides,
    _clone_panels,
    _extract_terminal_session,
    _load_machine_inventory,
    _carry_over_priorities,
    _load_normalized_control_sessions,
    _load_templates,
    _normalize_control_session,
    _normalize_session_tab,
    _save_machine_inventory,
    _save_normalized_control_sessions,
    _sessions_version,
    _set_terminal_session,
    _tab_slug,
)
from tmux import (
    SEND_KEY_ALLOWLIST,
    TMUX_ACTIONS,
    _ensure_tmux_session,
    _fetch_remote_agents,
    _fetch_remote_tmux_sessions,
    _kill_tmux_session,
    _list_local_agents,
    _list_tmux_sessions,
    _run_tmux_action,
    _send_keys_tmux,
    _start_agent_local,
    _start_remote_agent,
    _stop_agent_local,
    _stop_remote_agent,
    _tmux_session_exists,
)
from sandbox import (
    branch_sandbox,
    branch_sandbox_proxy,
    clone_sandbox,
    clone_sandbox_proxy,
    create_sandbox,
    create_sandbox_proxy,
    list_sandboxes,
    list_sandboxes_proxy,
    stop_sandbox,
    stop_sandbox_proxy,
)
from updates import (
    _fetch_remote_update_diagnostics,
    _local_update_diagnostics,
    _machine_host_from_inventory,
    _schedule_remote_update_local,
    _schedule_remote_update_proxy,
)
from workspace_builtins import router as workspace_builtins_router

app = FastAPI()
app.add_middleware(ForwardedMiddleware)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
app.include_router(workspace_builtins_router)


@app.middleware("http")
async def add_clipboard_permissions_policy(request, call_next):
    response = await call_next(request)
    response.headers["Permissions-Policy"] = "clipboard-read=*, clipboard-write=*"
    # Force revalidation of UI assets so browsers never serve a stale bundle
    # after a deploy (they still get 304s when unchanged via etag/last-modified).
    if request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# ── Remote machine proxy ──────────────────────────────────────────────────────

def _fetch_remote_servers(host: str, port: int) -> dict[str, Any]:
    cleaned_host = _normalize_host(host)
    if _is_local_host(cleaned_host):
        return {
            "ok": True,
            "servers": _apply_port_overrides(_load_machine_inventory()),
            "host": socket.gethostname(),
            "source": "local",
        }

    url = f"http://{cleaned_host}:{port}/servers"
    req = UrlRequest(url, method="GET")
    try:
        with urlopen(req, timeout=2.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, list):
                raise ValueError("invalid response shape")
            return {
                "ok": True,
                "servers": payload,
                "host": cleaned_host,
                "source": "proxy",
            }
    except Exception as exc:
        return {
            "ok": False,
            "servers": [],
            "host": cleaned_host,
            "source": "proxy",
            "error": str(exc),
        }


# ── Agents discovery text ─────────────────────────────────────────────────────

def _agents_text(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"""SlashAgents-Version: 0.1
API: Web Terminal Hub

Context:
- This API manages a local web-terminal dashboard and panel tabs.
- UI profile state is persisted in client localStorage.
- GET /servers returns bootstrap defaults from machines.json (or legacy servers.json).

Auth:
- None (local/private network use).

Base URLs:
- Active base: {base}

Limits:
- Designed for low-frequency control operations (human-driven updates).

Retries:
- Retry 5xx and network failures with exponential backoff.
- Do not retry 4xx validation errors without changing the request.

Idempotency:
- POST /tab is label-upsert within a server (same label updates existing panel).

Errors:
- 400 invalid protocol/path/payload
- 404 server not found (when creating tab without ip)
- 500 malformed machines.json

Specs:
- OpenAPI: {base}/openapi.json
- Docs: {base}/docs

Runtime:
- Mode: GET {base}/api/info
- Machine inventory: GET {base}/machines
- Legacy inventory alias: GET {base}/servers
- Control context: GET {base}/control/context
- Control-side sessions: GET/PUT {base}/sessions
- Session detail: GET {base}/sessions/<session_name>
- Agent tab upsert: POST {base}/sessions/<session_name>/tabs
- Agent tab delete: DELETE {base}/sessions/<session_name>/tabs
- panel health probe: GET {base}/panel/status?host=<ip>&port=<port>
- local services: GET {base}/services
- remote services: GET {base}/services/proxy?host=<ip>&port=7000
- stop local service: POST {base}/services/stop
- stop remote service: POST {base}/services/stop/proxy
- tmux sessions: GET {base}/tmux/sessions
- tmux sessions by host: GET {base}/tmux/sessions/proxy?host=<ip>&port=7000
- local agents: GET {base}/agents/runtime
- remote agents: GET {base}/agents/runtime/proxy?host=<ip>&port=7000
- start local agent: POST {base}/agents/start
- start remote agent: POST {base}/agents/start/proxy
- stop local agent: POST {base}/agents/stop
- stop remote agent: POST {base}/agents/stop/proxy
- schedule local remote-stack update: POST {base}/admin/update-remote
- schedule proxied remote-stack update: POST {base}/admin/update-remote/proxy

Queue (prompts waiting for an agent; any agent can read and write):
- add: POST {base}/queue {{prompt, name?, machine?, workspace?, folder?, priority?: P0|P1|P2}}
  (machine = RR machine name, e.g. gx10; default: the machine you call from)
- take next: POST {base}/queue/next {{machine?, workspace?, folder?, pid?, proc_start?, session_id?}}
  -> {{task}} or 204 when empty. Most urgent first (P0, P1, P2, none; oldest first).
  A task stays yours while your Claude process (pid + proc_start) is alive; when it
  ends the task goes back to waiting. Without a pid you hold it 24h per heartbeat.
- finish: POST {base}/queue/<id>/done {{note?}}   give up: POST {base}/queue/<id>/release {{note?}}
- list: GET {base}/queue?status=waiting,taken&machine=<name>
- edit/cancel a waiting task: PATCH / DELETE {base}/queue/<id>
- archive a done task (hides it in the Sessions view): POST {base}/queue/<id>/archive
- easiest from a shell: the rr-queue command in the remote-rider repo
  (rr-queue next | done "note" | release | add "prompt" | list); it reads .rr.
- loop recipe for an agent: run `rr-queue next`; if it prints a task, do it, then
  `rr-queue done "<one-line result>"`; repeat. Exit code 3 means the queue is empty.

Start Claude now (what the Sessions view's + button does):
- POST {base}/claude/start {{workspace, prompt, name?, folder?, priority?, task_id?}} opens a new window in
  the workspace's byobu session running claude with the prompt (normal permissions).
- POST {base}/claude/send {{session_id, prompt, task_id?}} types the prompt into a running Claude
  session on the control machine (one from GET {base}/claude/sessions that has a tmux_pane).
- task_id (start/send): run a waiting queued task by hand; it is marked done, linked to that session.
- schedule fleet remote-stack update: POST {base}/admin/update-all-remotes
- inspect local update diagnostics: POST {base}/admin/update-diagnostics
- inspect proxied update diagnostics: POST {base}/admin/update-diagnostics/proxy
- machine panels by host: GET {base}/machines/proxy?host=<ip>&port=7000
- legacy machine-panels alias: GET {base}/servers/proxy?host=<ip>&port=7000
- kill tmux session: POST {base}/tmux/kill
- Add/update tab: POST {base}/tab
- Add/remove remote: POST {base}/remote
- Reorder remotes: POST {base}/remote/reorder
- Remove + kill tmux session: POST {base}/remote with action=remove_kill

Example:
curl -X POST {base}/tab \\
  -H 'content-type: application/json' \\
  -d '{{"server":"netochka","label":"Agent","port":9001,"path":"/","ip":"100.119.43.10"}}'

curl -X POST {base}/remote \\
  -H 'content-type: application/json' \\
  -d '{{"action":"add","name":"netochka-job2","display":"netochka","ip":"100.119.43.10","base":"netochka","position":"top","terminal_session":"webterm"}}'

curl -X POST {base}/sessions/netochka-job1/tabs \\
  -H 'content-type: application/json' \\
  -d '{{"label":"Preview","service":"preview","port":8123,"path":"/","protocol":"http","activate":true}}'

curl -X POST {base}/agents/start/proxy \\
  -H 'content-type: application/json' \\
  -d '{{"host":"100.119.43.10","name":"agent-review","command":"codex --dangerously-bypass-approvals-and-sandbox","session_name":"demo-session"}}'

curl -X POST {base}/admin/update-remote/proxy \\
  -H 'content-type: application/json' \\
  -d '{{"host":"100.119.43.10","branch":"main"}}'

curl -X POST {base}/admin/update-all-remotes \\
  -H 'content-type: application/json' \\
  -d '{{"branch":"main"}}'

curl -X POST {base}/admin/update-diagnostics/proxy \\
  -H 'content-type: application/json' \\
  -d '{{"host":"100.119.43.10","branch":"main"}}'

Sandbox (Docker-based isolated Claude sessions):
- List local containers: GET {base}/sandbox/list
- List containers on remote hub: GET {base}/sandbox/list/proxy?host=<ip>&hub_port=7000
- Create sandbox: POST {base}/sandbox/create
- Create sandbox on remote hub: POST {base}/sandbox/create/proxy
- Stop & remove sandbox: POST {base}/sandbox/stop
- Stop & remove on remote hub: POST {base}/sandbox/stop/proxy
- Clone container to new branch: POST {base}/sandbox/clone
- Clone container on remote hub: POST {base}/sandbox/clone/proxy
- Spawn sibling from same source: POST {base}/sandbox/branch (callable from inside a container via $HUB_HOST/$HUB_PORT env vars)
- Spawn sibling on remote hub: POST {base}/sandbox/branch/proxy

Sandbox env vars injected into each container:
- HUB_HOST=host.docker.internal  (resolves to the host running remote-rider)
- HUB_PORT=<hub port>
- CONTAINER_NAME=<container name>
- BRANCH=<branch name>
- REPO_URL=<git url>  (if cloned from GitHub)

curl -X POST {base}/sandbox/create \\
  -H 'content-type: application/json' \\
  -d '{{"branch":"feature/xyz","repo_url":"https://github.com/user/repo"}}'

curl -X POST {base}/sandbox/create \\
  -H 'content-type: application/json' \\
  -d '{{"branch":"main","local_path":"/home/user/myproject"}}'

curl -X POST $HUB_HOST:$HUB_PORT/sandbox/branch \\
  -H 'content-type: application/json' \\
  -d '{{"container_id":"'"$CONTAINER_NAME"'","new_branch":"feature/review"}}'

curl -X POST {base}/sandbox/stop \\
  -H 'content-type: application/json' \\
  -d '{{"container_id":"abc123def456"}}'
"""


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (HERE / "index.html").read_text()


@app.get("/recent")
def recent_page() -> RedirectResponse:
    # Relative, so it stays under whatever origin served it (tailnet or gateway).
    return RedirectResponse("/?view=latest")


def _local_workspaces() -> list[dict[str, Any]]:
    with SESSIONS_LOCK:
        workspaces = _load_normalized_control_sessions()
    return [w for w in workspaces if _is_local_host((w.get("machine") or {}).get("host") or "")]


@app.get("/claude/sessions")
def claude_sessions() -> dict[str, Any]:
    _require_control_api()
    _require_runtime_api()
    return {
        "sessions": _list_claude_sessions(_local_workspaces()),
        "priorities": _load_claude_priorities(),
        "pins": _load_claude_pins(),
        "host": socket.gethostname(),
    }


@app.post("/claude/attach")
def claude_attach(payload: ClaudeAttachRequest) -> dict[str, Any]:
    """Open (or reuse) a tmux window attached to a background Claude session."""
    _require_control_api()
    _require_runtime_api()
    row = next(
        (r for r in _list_claude_sessions(_local_workspaces())
         if r["session_id"] == payload.session_id and r["background"]),
        None,
    )
    if row is None or not row["workspace_tmux"]:
        raise HTTPException(status_code=404, detail="no background session with a workspace for that id")
    label = "bg: " + (row["title"] or row["name"] or row["job_id"])[:24]
    window = _attach_claude_window(row["job_id"], row["workspace_tmux"], row["cwd"], label)
    if window is None:
        raise HTTPException(status_code=500, detail="could not open a tmux window")
    return {"workspace": row["workspace"], "window": window}


@app.post("/claude/pins")
def claude_pins(payload: ClaudePinRequest) -> dict[str, Any]:
    """Pin a session to the top of the Sessions view (or unpin it)."""
    _require_control_api()
    return {"pins": _set_claude_pin(payload.session_id, payload.pinned)}


@app.post("/claude/priorities")
def claude_priorities(payload: ClaudePriorityRequest) -> dict[str, Any]:
    _require_control_api()
    return {"priorities": _set_claude_priority(payload.session_id, payload.priority)}


# --- Launch (start Claude now) and queue (prompts agents pull) -------------------
# Design: docs/superpowers/specs/2026-11-05-launch-and-queue-design.md

def _hub_call(host: str, path: str, body: dict[str, Any] | None = None, timeout: float = 5) -> Any:
    """JSON call to another machine's hub (POST when body is given). Raises on failure."""
    req = UrlRequest(
        f"http://{_normalize_host(host)}:7000{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"content-type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _hub_error(host: str, exc: Exception) -> HTTPException:
    code = getattr(exc, "code", None)
    if code == 404:
        return HTTPException(status_code=502, detail=f"the hub on {host} doesn't support this yet (update it)")
    detail = getattr(exc, "reason", None) or str(exc)
    return HTTPException(status_code=502, detail=f"hub on {host}: {detail}")


def _machine_name(value: str) -> str:
    """A machine's inventory name, given its name or IP (unknown values pass through)."""
    value = (value or "").strip()
    for m in servers():
        if value and value.lower() in {str(m.get("name") or "").lower(), str(m.get("ip") or "").lower()}:
            return str(m.get("name"))
    return value


def _local_machine_name() -> str | None:
    return next((str(m.get("name")) for m in servers() if _is_local_host(str(m.get("ip") or ""))), None)


def _caller_machine(request: Request) -> str | None:
    """Inventory name of the machine a request comes from (by its tailnet IP; loopback = here)."""
    ip = (request.client.host if request.client else "") or ""
    for m in servers():
        mip = str(m.get("ip") or "")
        if mip and (mip == ip or (ip in ("127.0.0.1", "::1") and _is_local_host(mip))):
            return str(m.get("name"))
    return None


def _queue_machine(value: str | None, request: Request) -> str:
    machine = _machine_name(value) if value else _caller_machine(request)
    if not machine:
        raise HTTPException(status_code=400, detail="machine is required (couldn't tell which machine you are)")
    return machine


def _machine_host(name: str) -> str | None:
    for m in servers():
        if str(m.get("name") or "") == name:
            return str(m.get("ip") or "") or None
    return None


def _control_workspace(name: str) -> dict[str, Any]:
    with SESSIONS_LOCK:
        workspaces = _load_normalized_control_sessions()
    for workspace in workspaces:
        if workspace.get("name") == name:
            return workspace
    raise HTTPException(status_code=404, detail=f"no workspace {name}")


@app.post("/claude/launch")
def claude_launch(payload: ClaudeLaunchRequest) -> dict[str, Any]:
    """Runtime: byobu F2 + `claude "<prompt>"` in a folder, without switching windows."""
    _require_runtime_api()
    folder = os.path.expanduser(payload.folder)
    _ensure_tmux_session(payload.tmux_session, folder if os.path.isdir(folder) else None)
    window = _claude_launch_window(
        payload.tmux_session, folder, payload.prompt, payload.session_id, payload.label, payload.autonomous,
        name=payload.name,
    )
    if window is None:
        raise HTTPException(status_code=500, detail="could not open a tmux window")
    return {"window": window, "session_id": payload.session_id}


@app.post("/claude/alive")
def claude_alive(payload: ClaudeAliveRequest) -> dict[str, Any]:
    """Runtime: which of these exact processes (pid + start time) are still running."""
    _require_runtime_api()
    return {"alive": _procs_alive([(p.pid, p.proc_start) for p in payload.procs])}


@app.get("/fs/dirs")
def fs_dirs(path: str | None = Query(default=None, max_length=2000)) -> dict[str, Any]:
    """Runtime: subfolders of a folder under the user's home (for the folder picker)."""
    _require_runtime_api()
    return _list_dirs(path)


@app.get("/claude/dirs")
def claude_dirs(machine: str = Query(..., max_length=255), path: str | None = Query(default=None, max_length=2000)) -> dict[str, Any]:
    """Control: folder picker for any machine (proxied to that machine's hub)."""
    _require_control_api()
    host = _machine_host(_machine_name(machine))
    if host is None:
        raise HTTPException(status_code=404, detail=f"unknown machine {machine}")
    if _is_local_host(host):
        return _list_dirs(path)
    query = f"?path={quote(path)}" if path else ""
    try:
        return _hub_call(host, f"/fs/dirs{query}")
    except Exception as exc:  # noqa: BLE001 - surfaced to the UI
        raise _hub_error(host, exc) from exc


@app.get("/claude/launch-options")
def claude_launch_options() -> dict[str, Any]:
    """Control: machines and workspaces for the New task form."""
    _require_control_api()
    with SESSIONS_LOCK:
        workspaces = _load_normalized_control_sessions()
    rows = []
    for w in workspaces:
        host = (w.get("machine") or {}).get("host") or ""
        local = _is_local_host(host)
        rows.append({
            "name": w.get("name"),
            "display": w.get("display") or w.get("name"),
            "color": w.get("color"),
            "machine": _machine_name(host) or (w.get("machine") or {}).get("name"),
            "tmux": _claude_workspace_tmux(w),
            "folder": _claude_default_folder(w) if local else (w.get("project") or None),
        })
    machines_out = [{"name": m.get("name"), "host": m.get("ip"), "local": _is_local_host(str(m.get("ip") or ""))}
                    for m in servers()]
    return {"machines": machines_out, "workspaces": rows}


@app.post("/claude/start")
def claude_start(payload: ClaudeStartRequest, request: Request) -> dict[str, Any]:
    """Control: start a Claude task now in a workspace's byobu session (new window)."""
    _require_control_api()
    # Autonomous (no permission checks) only from the RR page itself, so agents using
    # the API can't launch unchecked sessions for each other. Browsers set this header
    # and scripts can't from a page; a deliberate curl can, so this is a guard rail.
    if payload.autonomous and request.headers.get("sec-fetch-site") != "same-origin":
        raise HTTPException(status_code=403, detail="autonomous starts are only allowed from the RemoteRider page")
    if payload.task_id:
        _queue_waiting(payload.task_id)
    workspace = _control_workspace(payload.workspace)
    tmux_session = _claude_workspace_tmux(workspace) or payload.workspace
    host = (workspace.get("machine") or {}).get("host") or ""
    local = _is_local_host(host)
    folder = (payload.folder or "").strip() or (
        _claude_default_folder(workspace) if local else workspace.get("project")
    ) or "~"
    session_id = str(_uuid.uuid4())
    name = " ".join((payload.name or "").split()) or None
    words = " ".join(payload.prompt.split())
    label = name or ("✦ " + words[:22]).strip()
    launch = ClaudeLaunchRequest(
        tmux_session=tmux_session, folder=folder, prompt=payload.prompt,
        session_id=session_id, label=label, name=name, autonomous=payload.autonomous,
    )
    if payload.priority:
        _set_claude_priority(session_id, payload.priority)
    try:
        if local:
            result = claude_launch(launch)
        else:
            try:
                result = _hub_call(host, "/claude/launch", launch.model_dump(), timeout=15)
            except Exception as exc:  # noqa: BLE001
                raise _hub_error(host, exc) from exc
    except Exception:
        if payload.priority:
            _set_claude_priority(session_id, None)
        raise
    if payload.task_id:
        _queue_hand_off(payload.task_id, {
            "machine": _machine_name(host), "session_id": session_id, "name": name or label, "folder": folder,
        }, f"started in {workspace.get('display') or workspace.get('name')}")
    return {
        "workspace": workspace.get("name"),
        "machine": _machine_name(host),
        "folder": folder,
        "window": result.get("window"),
        "session_id": session_id,
    }


@app.post("/claude/send")
def claude_send(payload: ClaudeSendRequest) -> dict[str, Any]:
    """Type a prompt into a running Claude session on this machine (Send to)."""
    _require_control_api()
    _require_runtime_api()
    if payload.task_id:
        _queue_waiting(payload.task_id)
    row = next((r for r in _list_claude_sessions(_local_workspaces())
                if r["session_id"] == payload.session_id), None)
    if row is None:
        raise HTTPException(status_code=404, detail="that session isn't running any more")
    if not row.get("tmux_pane"):
        raise HTTPException(status_code=409, detail="that session has no terminal to type into "
                            "(a background session: open it first)")
    if not _send_to_pane(row["tmux_pane"], payload.prompt):
        raise HTTPException(status_code=500, detail="could not type into its terminal")
    who = row.get("title") or row.get("name") or payload.session_id[:8]
    if payload.task_id:
        _queue_hand_off(payload.task_id, {
            "machine": _local_machine_name(),
            "session_id": payload.session_id, "name": who, "folder": row.get("cwd"),
        }, f"sent to {who}")
    return {"session_id": payload.session_id, "workspace": row.get("workspace"),
            "window": row.get("tmux_window"), "title": who}


_QUEUE_REAP_EVERY_S = 30
_queue_reaped_at = 0.0


def _queue_alive(machine: str, procs: list[tuple[int, str | None]]) -> list[bool] | None:
    host = _machine_host(machine)
    if host is None:
        return None
    if _is_local_host(host):
        return _procs_alive(procs)
    try:
        answer = _hub_call(host, "/claude/alive",
                           {"procs": [{"pid": p, "proc_start": s} for p, s in procs]}, timeout=3)
        alive = answer.get("alive")
        return alive if isinstance(alive, list) and len(alive) == len(procs) else None
    except Exception:  # noqa: BLE001 - unreachable: keep tasks taken
        return None


def _queue_reap(force: bool = False) -> None:
    global _queue_reaped_at
    now = _time.monotonic()
    if not force and now - _queue_reaped_at < _QUEUE_REAP_EVERY_S:
        return
    _queue_reaped_at = now
    _queue.reap(_queue_alive)


def _queue_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except _queue.QueueError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc


def _queue_waiting(task_id: str) -> None:
    task = _queue_call(_queue.get, task_id)
    if task.get("status") != "waiting":
        raise HTTPException(status_code=409, detail=f"that task is {task.get('status')} now, not waiting")


def _queue_hand_off(task_id: str, taker: dict[str, Any], note: str) -> None:
    try:
        _queue.hand_off(task_id, taker, note)
    except _queue.QueueError:
        pass  # taken meanwhile; the run itself already happened


@app.get("/queue")
def queue_list(status: str | None = Query(default=None, max_length=100),
               machine: str | None = Query(default=None, max_length=255)) -> dict[str, Any]:
    """Tasks, most urgent first. status: comma list of waiting,taken,done,cancelled."""
    _require_control_api()
    _queue_reap()
    return {"tasks": _queue.list_tasks(status=status, machine=_machine_name(machine) if machine else None)}


@app.post("/queue")
def queue_add(payload: QueueAddRequest, request: Request) -> dict[str, Any]:
    _require_control_api()
    fields = payload.model_dump()
    fields["machine"] = _queue_machine(payload.machine, request)
    return {"task": _queue_call(_queue.add, fields)}


@app.post("/queue/next")
def queue_next(payload: QueueNextRequest, request: Request):
    """Take the most urgent waiting task for this machine (and workspace/folder). 204 if none."""
    _require_control_api()
    _queue_reap()
    task = _queue.take_next(
        _queue_machine(payload.machine, request),
        {"pid": payload.pid, "proc_start": payload.proc_start, "session_id": payload.session_id, "name": payload.name},
        workspace=payload.workspace,
        folder=payload.folder,
    )
    if task is None:
        return Response(status_code=204)
    return {"task": task}


@app.post("/queue/{task_id}/done")
def queue_done(task_id: str, payload: QueueNoteRequest) -> dict[str, Any]:
    _require_control_api()
    return {"task": _queue_call(_queue.finish, task_id, payload.note)}


@app.post("/queue/{task_id}/release")
def queue_release(task_id: str, payload: QueueNoteRequest) -> dict[str, Any]:
    _require_control_api()
    return {"task": _queue_call(_queue.release, task_id, payload.note)}


@app.post("/queue/{task_id}/heartbeat")
def queue_heartbeat(task_id: str) -> dict[str, Any]:
    _require_control_api()
    return {"task": _queue_call(_queue.heartbeat, task_id)}


@app.post("/queue/{task_id}/archive")
def queue_archive(task_id: str) -> dict[str, Any]:
    """Hide a done task from the Sessions view."""
    _require_control_api()
    return {"task": _queue_call(_queue.archive, task_id)}


@app.patch("/queue/{task_id}")
def queue_update(task_id: str, payload: QueueUpdateRequest) -> dict[str, Any]:
    _require_control_api()
    fields = payload.model_dump(exclude_unset=True)
    if fields.get("machine"):
        fields["machine"] = _machine_name(fields["machine"])
    return {"task": _queue_call(_queue.update, task_id, fields)}


@app.delete("/queue/{task_id}")
def queue_cancel(task_id: str) -> dict[str, Any]:
    _require_control_api()
    return {"task": _queue_call(_queue.cancel, task_id)}


@app.get("/api/info")
def api_info() -> dict[str, Any]:
    mode = _run_mode()
    return {
        "mode": mode,
        "control_api": _control_api_enabled(),
        "runtime_api": _runtime_api_enabled(),
    }


@app.get("/control/context")
def control_context() -> dict[str, Any]:
    _require_control_api()
    with SESSIONS_LOCK:
        sessions = _load_normalized_control_sessions()
    return {
        "mode": _run_mode(),
        "machines": servers(),
        "sessions": sessions,
        "session_templates": _load_templates(),
        "via_gateway": via_gateway(),
        "hub_host": os.getenv("PUBLIC_HOST", ""),
    }


@app.get("/servers")
def servers() -> list[dict]:
    return _apply_port_overrides(_load_machine_inventory())


@app.get("/machines")
def machines() -> list[dict]:
    return servers()


@app.get("/session-templates")
def session_templates() -> list[dict[str, Any]]:
    return _load_templates()


@app.get("/sessions")
def sessions() -> dict[str, Any]:
    _require_control_api()
    with SESSIONS_LOCK:
        normalized = _load_normalized_control_sessions()
        return {
            "sessions": normalized,
            "version": _sessions_version(normalized),
            "storage": str(HERE / "sessions.json"),
        }


def _tmux_name_for_session(sess: dict) -> str | None:
    """Pull the tmux session name out of a Terminal tab's `?arg=X` path."""
    for tab in sess.get("tabs") or []:
        if (tab.get("service") or "").strip() != "terminal":
            continue
        path = tab.get("path") or ""
        # Expect `/?arg=<name>` possibly with extra params.
        m = re.search(r"[?&]arg=([^&]+)", path)
        if m:
            return _url_unquote(m.group(1))
    return None


def _ensure_tmux_for_new_sessions(previous: list[dict], current: list[dict]) -> None:
    """Fire-and-forget: for every session that's new since the previous save,
    pre-create its tmux session via byobu-tmux on the target host. Keeps the
    tmux server bootstrapped under byobu's profile from the start, so the
    first ttyd connect doesn't race against a plain-tmux server coming up."""
    prev_names = {s.get("name") for s in previous}
    for sess in current:
        name = sess.get("name")
        if not name or name in prev_names:
            continue
        tmux_name = _tmux_name_for_session(sess) or name
        host = (sess.get("machine") or {}).get("host") or ""
        try:
            if not host or _is_local_host(_normalize_host(host)):
                _ensure_tmux_session(tmux_name, cwd=None)
            else:
                body = json.dumps({"session": tmux_name}).encode("utf-8")
                req = UrlRequest(
                    f"http://{_normalize_host(host)}:7000/tmux/ensure",
                    data=body,
                    headers={"content-type": "application/json"},
                    method="POST",
                )
                try:
                    with urlopen(req, timeout=2):
                        pass
                except Exception:
                    pass   # non-blocking; UI falls back to lazy terminal-entry.sh
        except Exception:
            pass


@app.put("/sessions")
def replace_sessions(payload: SessionsPutRequest):
    _require_control_api()
    normalized = [s for s in (_normalize_control_session(row) for row in payload.sessions) if s]
    with SESSIONS_LOCK:
        current = _load_normalized_control_sessions()
        # Optimistic concurrency: reject a write based on a stale view so a
        # browser reorder can't clobber a tab an agent just added. The client
        # rebases onto the returned current state and retries.
        if payload.base_version is not None:
            current_version = _sessions_version(current)
            if payload.base_version != current_version:
                return JSONResponse(
                    status_code=409,
                    content={
                        "error": "version_conflict",
                        "sessions": current,
                        "version": current_version,
                    },
                )
        _carry_over_priorities(payload.sessions, normalized, current)
        _save_normalized_control_sessions(normalized)
    _ensure_tmux_for_new_sessions(current, normalized)
    return {
        "status": "ok",
        "count": len(normalized),
        "version": _sessions_version(normalized),
        "storage": str(HERE / "sessions.json"),
    }


@app.get("/sessions/{session_name}")
def session_by_name(session_name: str) -> dict[str, Any]:
    _require_control_api()
    with SESSIONS_LOCK:
        all_sessions = _load_normalized_control_sessions()
    session = next((row for row in all_sessions if row.get("name") == session_name), None)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return {"session": session}


@app.get("/agents/runtime")
def agents_runtime() -> dict[str, Any]:
    _require_runtime_api()
    return {
        "host": socket.gethostname(),
        "source": "local",
        "agents": _list_local_agents(),
    }


@app.get("/agents/runtime/proxy")
def agents_runtime_proxy(host: str = Query(...), port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    return _fetch_remote_agents(host, port)


@app.post("/agents/start")
def agents_start(payload: AgentStartRequest) -> dict[str, Any]:
    _require_runtime_api()
    return _start_agent_local(payload)


@app.post("/agents/start/proxy")
def agents_start_proxy(payload: AgentStartProxyRequest) -> dict[str, Any]:
    return _start_remote_agent(payload)


@app.post("/agents/stop")
def agents_stop(payload: AgentStopRequest) -> dict[str, Any]:
    _require_runtime_api()
    return _stop_agent_local(payload)


@app.post("/agents/stop/proxy")
def agents_stop_proxy(payload: AgentStopProxyRequest) -> dict[str, Any]:
    return _stop_remote_agent(payload)


@app.post("/admin/update-remote")
def admin_update_remote(payload: RemoteUpdateRequest) -> dict[str, Any]:
    _require_runtime_api()
    return _schedule_remote_update_local(payload.branch)


@app.post("/admin/update-remote/proxy")
def admin_update_remote_proxy(payload: RemoteUpdateProxyRequest) -> dict[str, Any]:
    return _schedule_remote_update_proxy(payload)


@app.post("/admin/update-all-remotes")
def admin_update_all_remotes(payload: UpdateAllRemotesRequest, background_tasks: BackgroundTasks) -> dict[str, Any]:
    _require_control_api()
    inventory = _load_machine_inventory()
    selected = set(payload.machines or [])
    results: list[dict[str, Any]] = []
    self_update_branch: str | None = None

    # Merge session machines into the update target list so any machine with
    # a session appears here without needing a separate machines.json entry.
    seen_hosts: set[str] = set()
    merged: list[dict[str, Any]] = []
    for m in inventory:
        h = _machine_host_from_inventory(m)
        if h:
            seen_hosts.add(h)
        merged.append(m)
    with SESSIONS_LOCK:
        sessions = _load_normalized_control_sessions()
    for s in sessions:
        machine = s.get("machine", {})
        host = str(machine.get("host", "")).strip()
        name = str(machine.get("name", "") or s.get("name", "")).strip()
        if not host or not name or host in seen_hosts or host == "127.0.0.1":
            continue
        seen_hosts.add(host)
        merged.append({"name": name, "ip": host})

    for machine in merged:
        name = str(machine.get("name", "")).strip()
        host = _machine_host_from_inventory(machine)
        if not name or not host:
            continue
        if selected and name not in selected:
            continue
        cleaned = _normalize_host(host)
        if _is_local_host(cleaned):
            # Defer local machine update via background task so the response is sent first
            self_update_branch = payload.branch
            result = {"status": "scheduled", "branch": payload.branch, "machine": name, "host": host}
        else:
            result = _schedule_remote_update_proxy(
                RemoteUpdateProxyRequest(host=host, hub_port=7000, branch=payload.branch)
            )
            result.setdefault("machine", name)
            result.setdefault("host", host)
        results.append(result)

    if not selected or "controller" in selected:
        self_update_branch = payload.branch
        results.append({"status": "scheduled", "machine": "controller", "host": "127.0.0.1", "branch": payload.branch})

    if self_update_branch is not None:
        background_tasks.add_task(_schedule_remote_update_local, self_update_branch, 3)

    return {
        "status": "ok",
        "branch": payload.branch,
        "results": results,
    }


@app.post("/admin/update-diagnostics")
def admin_update_diagnostics(payload: RemoteUpdateRequest) -> dict[str, Any]:
    _require_runtime_api()
    return _local_update_diagnostics(payload.branch)


@app.post("/admin/update-diagnostics/proxy")
def admin_update_diagnostics_proxy(payload: RemoteGitCheckProxyRequest) -> dict[str, Any]:
    return _fetch_remote_update_diagnostics(payload.host, payload.hub_port, payload.branch)


@app.post("/sessions/{session_name}/tabs")
def upsert_session_tab(session_name: str, payload: SessionTabUpsertRequest) -> dict[str, Any]:
    _require_control_api()
    normalized_tab = _normalize_session_tab(
        {
            "id": payload.tab_id or "",
            "label": payload.label,
            "service": payload.service,
            "port": payload.port,
            "path": payload.path,
            "protocol": payload.protocol,
            "ephemeral": payload.ephemeral,
            "new_tab": payload.new_tab,
        }
    )
    if normalized_tab is None:
        raise HTTPException(status_code=400, detail="invalid tab payload")

    with SESSIONS_LOCK:
        all_sessions = _load_normalized_control_sessions()
        session = next((row for row in all_sessions if row.get("name") == session_name), None)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")

        machine = session.setdefault("machine", {})
        if payload.machine_name:
            machine["name"] = payload.machine_name
        if payload.machine_host:
            machine["host"] = payload.machine_host

        tabs = session.setdefault("tabs", [])
        match = None
        requested_id = normalized_tab.get("id")
        for tab in tabs:
            if requested_id and tab.get("id") == requested_id:
                match = tab
                break
            if tab.get("label") == normalized_tab.get("label"):
                match = tab
                break

        action = "created"
        if match is None:
            tabs.append(normalized_tab)
            match = normalized_tab
        else:
            match.update(normalized_tab)
            action = "updated"
        if payload.new_tab is False:
            match.pop("new_tab", None)

        if payload.activate:
            session["active_tab"] = str(match.get("id") or match.get("label"))

        _save_normalized_control_sessions(all_sessions)

    return {
        "status": "ok",
        "action": action,
        "session": session,
        "tab": match,
    }


@app.delete("/sessions/{session_name}/tabs")
def delete_session_tab(session_name: str, payload: SessionTabDeleteRequest) -> dict[str, Any]:
    _require_control_api()
    if not payload.tab_id and not payload.label:
        raise HTTPException(status_code=400, detail="tab_id or label is required")

    with SESSIONS_LOCK:
        all_sessions = _load_normalized_control_sessions()
        session = next((row for row in all_sessions if row.get("name") == session_name), None)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")

        tabs = session.setdefault("tabs", [])
        target_index = next(
            (
                idx
                for idx, tab in enumerate(tabs)
                if (payload.tab_id and tab.get("id") == payload.tab_id)
                or (payload.label and tab.get("label") == payload.label)
            ),
            None,
        )
        if target_index is None:
            raise HTTPException(status_code=404, detail="tab not found")

        removed = tabs.pop(target_index)
        if session.get("active_tab") in {removed.get("id"), removed.get("label")}:
            session.pop("active_tab", None)

        _save_normalized_control_sessions(all_sessions)

    return {
        "status": "ok",
        "removed": removed,
        "session": session,
    }


@app.get("/panel/status")
def panel_status(
    host: str = Query("127.0.0.1"),
    port: int = Query(..., ge=1, le=65535),
    timeout_ms: int = Query(650, ge=100, le=5000),
) -> dict[str, Any]:
    cleaned_host = _normalize_host(host)
    probe_host = "127.0.0.1" if _is_local_host(cleaned_host) else cleaned_host
    result = _probe_panel_port(probe_host, port, timeout_ms=timeout_ms)
    result["host"] = cleaned_host
    result["port"] = port
    return result


@app.get("/services")
def services_status() -> dict[str, Any]:
    _require_runtime_api()
    return _local_services_snapshot()


@app.get("/services/proxy")
def services_proxy(host: str = Query(...), port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    return _fetch_remote_services(host, port)


@app.post("/services/stop")
def stop_service(payload: ServiceStopRequest) -> dict[str, Any]:
    _require_runtime_api()
    return _kill_service_by_port(payload.port)


@app.post("/services/stop/proxy")
def stop_service_proxy(payload: ServiceStopProxyRequest) -> dict[str, Any]:
    return _kill_remote_service(payload.host, payload.hub_port, payload.port)


@app.get("/tmux/sessions")
def tmux_sessions() -> dict[str, Any]:
    _require_runtime_api()
    return {
        "available": bool(shutil.which("tmux")),
        "sessions": _list_tmux_sessions(),
        "host": socket.gethostname(),
    }


@app.get("/tmux/sessions/proxy")
def tmux_sessions_proxy(host: str = Query(...), port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    return _fetch_remote_tmux_sessions(host, port)


@app.get("/servers/proxy")
def servers_proxy(host: str = Query(...), port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    return _fetch_remote_servers(host, port)


@app.get("/machines/proxy")
def machines_proxy(host: str = Query(...), port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    return _fetch_remote_servers(host, port)


@app.post("/tmux/ensure")
def tmux_ensure(payload: TmuxEnsureRequest) -> dict[str, Any]:
    """Idempotently create a tmux session on this host via byobu-tmux
    (fallback: bare tmux). Returns {status: "exists"|"created", backend, ...}.
    Workspace-creation tooling should call this once per new workspace so the
    tmux server bootstraps under byobu's profile from the start."""
    _require_runtime_api()
    session = payload.session.strip()
    if not session:
        raise HTTPException(status_code=400, detail="session is required")
    return _ensure_tmux_session(session, payload.cwd)


@app.post("/tmux/ensure/proxy")
def tmux_ensure_proxy(payload: TmuxEnsureProxyRequest) -> dict[str, Any]:
    """Create a tmux session on a remote host via its hub."""
    host = _normalize_host(payload.host)
    session = payload.session.strip()
    if not session:
        raise HTTPException(status_code=400, detail="session is required")
    url = f"http://{host}:{payload.port}/tmux/ensure"
    body = {"session": session}
    if payload.cwd:
        body["cwd"] = payload.cwd
    req = UrlRequest(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=3) as resp:
            remote_payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(remote_payload, dict):
                remote_payload.setdefault("source", "proxy")
                return remote_payload
    except Exception as exc:
        return {"status": "error", "reason": str(exc), "host": host, "session": session, "source": "proxy"}
    return {"status": "error", "reason": "invalid response", "host": host, "session": session, "source": "proxy"}


@app.post("/tmux/kill")
def tmux_kill(payload: TmuxKillRequest) -> dict[str, Any]:
    host = _normalize_host(payload.host)
    session = payload.session.strip()
    if not session:
        raise HTTPException(status_code=400, detail="session is required")

    if _is_local_host(host):
        if not shutil.which("tmux"):
            return {"status": "skipped", "reason": "tmux not available", "host": host, "session": session}
        if _kill_tmux_session(session):
            return {"status": "killed", "host": host, "session": session}
        if _tmux_session_exists(session):
            return {"status": "error", "reason": "unable to kill session", "host": host, "session": session}
        return {"status": "not_found", "host": host, "session": session}

    url = f"http://{host}:{payload.port}/tmux/kill"
    req = UrlRequest(
        url,
        data=json.dumps({"host": "127.0.0.1", "session": session, "port": payload.port}).encode("utf-8"),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=3) as resp:
            remote_payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(remote_payload, dict):
                remote_payload.setdefault("source", "proxy")
                return remote_payload
    except Exception as exc:
        return {"status": "error", "reason": str(exc), "host": host, "session": session, "source": "proxy"}

    return {"status": "error", "reason": "invalid response", "host": host, "session": session, "source": "proxy"}


@app.post("/tmux/select-window")
def tmux_select_window(payload: TmuxSelectWindowRequest) -> dict[str, Any]:
    _require_runtime_api()
    return {"status": "selected" if _select_tmux_window(payload.session, payload.window) else "error"}


@app.post("/tmux/send-keys")
def tmux_send_keys(payload: TmuxSendKeysRequest) -> dict[str, Any]:
    host = _normalize_host(payload.host)
    session = payload.session.strip()
    key = payload.key.strip()
    if not session:
        raise HTTPException(status_code=400, detail="session is required")
    is_action = key in TMUX_ACTIONS
    if not is_action and key not in SEND_KEY_ALLOWLIST:
        raise HTTPException(status_code=400, detail=f"unsupported key: {key}")

    if _is_local_host(host):
        if not shutil.which("tmux"):
            return {"status": "skipped", "reason": "tmux not available", "host": host, "session": session}
        if not _tmux_session_exists(session):
            return {"status": "not_found", "host": host, "session": session}
        ok = _run_tmux_action(session, key) if is_action else _send_keys_tmux(session, SEND_KEY_ALLOWLIST[key])
        if ok:
            return {"status": "sent", "host": host, "session": session, "key": key}
        return {"status": "error", "reason": "tmux command failed", "host": host, "session": session}

    url = f"http://{host}:{payload.port}/tmux/send-keys"
    req = UrlRequest(
        url,
        data=json.dumps({"host": "127.0.0.1", "session": session, "key": key, "port": payload.port}).encode("utf-8"),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=3) as resp:
            remote_payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(remote_payload, dict):
                remote_payload.setdefault("source", "proxy")
                return remote_payload
    except Exception as exc:
        return {"status": "error", "reason": str(exc), "host": host, "session": session, "source": "proxy"}

    return {"status": "error", "reason": "invalid response", "host": host, "session": session, "source": "proxy"}


@app.get("/agents", response_class=PlainTextResponse)
def agents(request: Request) -> str:
    return _agents_text(request)


@app.get("/.well-known/agents", response_class=PlainTextResponse)
def well_known_agents(request: Request) -> str:
    return _agents_text(request)


@app.get("/.well-known/agent-api", response_class=PlainTextResponse)
def well_known_agent_api(request: Request) -> str:
    return _agents_text(request)


@app.post("/tab")
def add_or_update_tab(payload: TabRequest) -> dict[str, Any]:
    panel_path = _normalize_path(payload.path)
    protocol = _normalize_protocol(payload.protocol)

    with SERVERS_LOCK:
        data = _load_machine_inventory()

        server = next((s for s in data if s.get("name") == payload.server), None)
        if server is None:
            if not payload.ip:
                raise HTTPException(
                    status_code=404,
                    detail="server not found; include 'ip' to create it",
                )
            server = {
                "name": payload.server,
                "ip": payload.ip,
                "panels": [],
            }
            data.append(server)
        elif payload.ip:
            server["ip"] = payload.ip

        panels = server.setdefault("panels", [])

        panel: dict[str, Any] = {
            "label": payload.label,
            "port": payload.port,
            "api": True,
        }
        if panel_path != "/":
            panel["path"] = panel_path
        if protocol != "http":
            panel["protocol"] = protocol

        existing = next((p for p in panels if p.get("label") == payload.label), None)
        if existing is None:
            panels.append(panel)
            action = "created"
        else:
            existing.clear()
            existing.update(panel)
            action = "updated"

        _save_machine_inventory(data)

    return {
        "status": "ok",
        "action": action,
        "server": server,
    }


@app.post("/remote")
def manage_remote(payload: RemoteRequest) -> dict[str, Any]:
    with SERVERS_LOCK:
        data = _load_machine_inventory()
        remote_index = next((i for i, s in enumerate(data) if s.get("name") == payload.name), None)

        if payload.action in {"remove", "remove_kill"}:
            if remote_index is None:
                raise HTTPException(status_code=404, detail="remote not found")
            removed = data.pop(remote_index)

            kill_result: dict[str, Any] | None = None
            if payload.action == "remove_kill":
                session = _extract_terminal_session(removed)
                kill_result = {
                    "requested": True,
                    "session": session,
                    "status": "skipped",
                    "reason": "",
                }

                if not session:
                    kill_result["reason"] = "no terminal panel/session found"
                elif not _is_local_server(removed):
                    kill_result["reason"] = "remote profile does not target this host"
                elif not shutil.which("tmux"):
                    kill_result["reason"] = "tmux not available on host"
                else:
                    shared = [
                        s
                        for s in data
                        if _is_local_server(s) and _extract_terminal_session(s) == session
                    ]
                    if shared:
                        kill_result["reason"] = "session still used by other profiles"
                        kill_result["shared_by"] = [str(s.get("name", "")) for s in shared]
                    elif _kill_tmux_session(session):
                        kill_result["status"] = "killed"
                        kill_result["reason"] = ""
                    elif _tmux_session_exists(session):
                        kill_result["reason"] = "unable to kill tmux session"
                    else:
                        kill_result["status"] = "not_found"
                        kill_result["reason"] = "tmux session not found"

            _save_machine_inventory(data)
            response = {
                "status": "ok",
                "action": "removed",
                "remote": removed,
                "servers": data,
            }
            if kill_result is not None:
                response["kill"] = kill_result
            return response

        if remote_index is None:
            if not payload.ip:
                raise HTTPException(status_code=400, detail="ip is required when creating a remote")

            panels: list[dict[str, Any]] = []
            if payload.base:
                base_server = next((s for s in data if s.get("name") == payload.base), None)
                if base_server is None:
                    raise HTTPException(status_code=404, detail="base server not found")
                panels = _clone_panels(base_server)

            if payload.terminal_session:
                _set_terminal_session(panels, payload.terminal_session)

            remote = {
                "name": payload.name,
                "ip": payload.ip,
                "panels": panels,
            }
            if payload.display:
                remote["display"] = payload.display
            if payload.position == "bottom":
                data.append(remote)
            else:
                data.insert(0, remote)
            action = "added"
        else:
            remote = data[remote_index]
            if payload.ip:
                remote["ip"] = payload.ip
            if payload.display is not None:
                if payload.display:
                    remote["display"] = payload.display
                else:
                    remote.pop("display", None)

            if payload.terminal_session:
                _set_terminal_session(remote.setdefault("panels", []), payload.terminal_session)

            if payload.position == "top" and remote_index != 0:
                data.insert(0, data.pop(remote_index))
            elif payload.position == "bottom" and remote_index != len(data) - 1:
                data.append(data.pop(remote_index))
            action = "updated"

        _save_machine_inventory(data)

    return {
        "status": "ok",
        "action": action,
        "remote": remote,
        "servers": data,
    }


@app.post("/sandbox/create")
def sandbox_create(payload: SandboxCreateRequest) -> dict[str, Any]:
    _require_runtime_api()
    return create_sandbox(branch=payload.branch, repo_url=payload.repo_url, local_path=payload.local_path, auth_path=payload.auth_path, image=payload.image)


@app.post("/sandbox/create/proxy")
def sandbox_create_proxy_route(payload: SandboxCreateProxyRequest) -> dict[str, Any]:
    _require_control_api()
    return create_sandbox_proxy(payload.host, payload.hub_port, branch=payload.branch, repo_url=payload.repo_url, local_path=payload.local_path, auth_path=payload.auth_path, image=payload.image)


@app.get("/sandbox/list")
def sandbox_list_local() -> dict[str, Any]:
    _require_runtime_api()
    return {"sandboxes": list_sandboxes(), "host": socket.gethostname()}


@app.get("/sandbox/list/proxy")
def sandbox_list_proxy_route(host: str = Query(...), hub_port: int = Query(7000, ge=1, le=65535)) -> dict[str, Any]:
    _require_control_api()
    return list_sandboxes_proxy(host, hub_port)


@app.post("/sandbox/stop")
def sandbox_stop_local(payload: SandboxStopRequest) -> dict[str, Any]:
    _require_runtime_api()
    return stop_sandbox(payload.container_id)


@app.post("/sandbox/stop/proxy")
def sandbox_stop_proxy_route(payload: SandboxStopProxyRequest) -> dict[str, Any]:
    _require_control_api()
    return stop_sandbox_proxy(payload.host, payload.hub_port, payload.container_id)


@app.post("/sandbox/clone")
def sandbox_clone_local(payload: SandboxCloneRequest) -> dict[str, Any]:
    _require_runtime_api()
    return clone_sandbox(payload.container_id, payload.new_branch)


@app.post("/sandbox/clone/proxy")
def sandbox_clone_proxy_route(payload: SandboxCloneProxyRequest) -> dict[str, Any]:
    _require_control_api()
    return clone_sandbox_proxy(payload.host, payload.hub_port, payload.container_id, payload.new_branch)


@app.post("/sandbox/branch")
def sandbox_branch_local(payload: SandboxBranchRequest) -> dict[str, Any]:
    _require_runtime_api()
    return branch_sandbox(payload.container_id, payload.new_branch)


@app.post("/sandbox/branch/proxy")
def sandbox_branch_proxy_route(payload: SandboxBranchProxyRequest) -> dict[str, Any]:
    _require_control_api()
    return branch_sandbox_proxy(payload.host, payload.hub_port, payload.container_id, payload.new_branch)


@app.post("/remote/reorder")
def reorder_remotes(payload: ReorderRequest) -> dict[str, Any]:
    with SERVERS_LOCK:
        data = _load_machine_inventory()
        existing_names = [str(s.get("name", "")) for s in data]

        if len(payload.order) != len(existing_names):
            raise HTTPException(status_code=400, detail="order length mismatch")
        if set(payload.order) != set(existing_names):
            raise HTTPException(status_code=400, detail="order must contain the same remote names")

        by_name = {str(s.get("name", "")): s for s in data}
        reordered = [by_name[name] for name in payload.order]
        _save_machine_inventory(reordered)

    return {
        "status": "ok",
        "servers": reordered,
    }
