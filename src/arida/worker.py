from __future__ import annotations

import json
import queue
import sys
import threading
import uuid

from .state import json_value


def call_rpc(script, method, args):
    # The pinned Frida SDK's exports proxy rewrites underscores to camelCase.
    # Its underlying RPC preserves user-defined JavaScript export names exactly.
    return script._rpc_request(["call", method, args], None)


class FridaRuntime:
    def __init__(self, address: str, emit, backend=None):
        if backend is None:
            import frida as backend
        self.backend, self.emit, self.address = backend, emit, address
        self.manager = backend.get_device_manager()
        self.device = self.manager.add_remote_device(address)
        self.sessions = {}
        self.scripts = {}
        self.spawned = set()
        self.timers = []
        self.gates = {}
        self.closed = False
        self.device.on("lost", lambda *args: emit("device.lost", {}))

    def session(self, key):
        session = self.sessions.get(key)
        if session is None or session.is_detached:
            raise ValueError(f"Session is detached or unknown: {key}")
        return session

    def script(self, key):
        script = self.scripts.get(key)
        if script is None:
            raise ValueError(f"Script is unloaded or unknown: {key}")
        self.session(script[0])
        return script[1]

    def later(self, seconds, callback):
        timer = threading.Timer(seconds, callback)
        timer.daemon = True
        timer.start()
        self.timers = [t for t in self.timers if t.is_alive()]
        self.timers.append(timer)
        return timer

    def resume(self, pid):
        self.device.resume(pid)
        self.spawned.discard(pid)
        return {"pid": pid, "resumed": True}

    def auto_resume(self, pid):
        if not self.closed and pid in self.spawned:
            try:
                self.resume(pid)
                self.emit("process.auto_resumed", {"pid": pid})
            except Exception as exc:
                self.emit("process.resume_error", {"pid": pid, "error": str(exc)})

    def dispatch(self, operation: str, p: dict):
        if operation == "ping":
            parameters = self.device.query_system_parameters()
            return {
                "frida_version": self.backend.__version__,
                "device": self.device.id,
                "system": parameters,
            }
        if operation == "processes":
            return [
                {"pid": x.pid, "name": x.name, "parameters": x.parameters}
                for x in self.device.enumerate_processes(scope=p.get("scope", "minimal"))
            ]
        if operation == "applications":
            return [
                {
                    "pid": x.pid,
                    "name": x.name,
                    "identifier": x.identifier,
                    "parameters": x.parameters,
                }
                for x in self.device.enumerate_applications(scope=p.get("scope", "minimal"))
            ]
        if operation == "spawn":
            pid = self.device.spawn(p["program"], **p.get("options", {}))
            self.spawned.add(pid)
            self.later(p.get("resume_after", 30), lambda: self.auto_resume(pid))
            return {"pid": pid, "suspended": True, "auto_resume_seconds": p.get("resume_after", 30)}
        if operation == "resume":
            return self.resume(p["pid"])
        if operation == "kill":
            self.device.kill(p["pid"])
            self.spawned.discard(p["pid"])
            return {"pid": p["pid"], "killed": True}
        if operation == "attach":
            session = self.device.attach(p["pid"])
            key = uuid.uuid4().hex
            self.sessions[key] = session
            session.on(
                "detached",
                lambda reason, crash=None: self.emit(
                    "session.detached",
                    {
                        "session_id": key,
                        "reason": str(reason),
                        "crash": str(crash) if crash else None,
                    },
                ),
            )
            return {"session_id": key, "pid": p["pid"]}
        if operation == "sessions":
            return [
                {
                    "session_id": k,
                    "detached": v.is_detached,
                    "scripts": [i for i, (s, _) in self.scripts.items() if s == k],
                }
                for k, v in self.sessions.items()
            ]
        if operation == "detach":
            key = p["session_id"]
            session = self.sessions.get(key)
            if session:
                if not session.is_detached:
                    session.detach()
                self.sessions.pop(key, None)
            for script_id in [k for k, (s, _) in self.scripts.items() if s == key]:
                self.scripts.pop(script_id)
            return {"detached": key}
        if operation == "load":
            session = self.session(p["session_id"])
            source = p["source"]
            if p.get("java_bridge", True):
                from importlib.resources import files

                bridge = files("arida").joinpath("agents", "bridge.js").read_text("utf-8")
                source = bridge + "\n" + source
            script = session.create_script(
                source, name=p.get("name", "arida"), runtime=p.get("runtime", "qjs")
            )
            key = uuid.uuid4().hex
            script.on(
                "message",
                lambda message, data: self.emit(
                    "script.message",
                    {
                        "script_id": key,
                        "session_id": p["session_id"],
                        "message": message,
                        "binary": data,
                    },
                ),
            )
            try:
                script.load()
            except BaseException:
                script.unload()
                raise
            self.scripts[key] = (p["session_id"], script)
            return {"script_id": key, "session_id": p["session_id"]}
        if operation == "unload":
            self.script(p["script_id"]).unload()
            self.scripts.pop(p["script_id"])
            return {"unloaded": p["script_id"]}
        if operation == "rpc":
            script = self.script(p["script_id"])
            # Invoke the exact exported name, including mixed case.
            return call_rpc(script, p["method"], p.get("args", []))
        if operation == "exports":
            return self.script(p["script_id"]).list_exports_sync()
        if operation == "post":
            import base64

            data = (
                base64.b64decode(p["data_base64"], validate=True) if p.get("data_base64") else None
            )
            self.script(p["script_id"]).post(p["message"], data)
            return {"posted": True}
        if operation == "gating":
            gate_id = p.get("session_id") or "device"
            previous = self.gates.pop(gate_id, None)
            if previous:
                previous[0].cancel()
            if p.get("session_id"):
                owner = self.session(p["session_id"])
                enable, disable = owner.enable_child_gating, owner.disable_child_gating
            else:
                owner = self.device
                enable, disable = owner.enable_spawn_gating, owner.disable_spawn_gating
            if p["enabled"]:
                enable()
                timer = self.later(p.get("duration", 30), lambda: self._disable_gating(disable))
                self.gates[gate_id] = (timer, disable)
            else:
                disable()
            return {"enabled": p["enabled"], "lease_seconds": p.get("duration", 30)}
        if operation == "pending":
            return {
                "spawn": [
                    {"pid": x.pid, "identifier": x.identifier}
                    for x in self.device.enumerate_pending_spawn()
                ],
                "children": [
                    {"pid": x.pid, "parent_pid": x.parent_pid, "identifier": x.identifier}
                    for x in self.device.enumerate_pending_children()
                ],
            }
        if operation == "close":
            self.close()
            return {"closed": True}
        raise ValueError(f"Unknown Frida operation: {operation}")

    def _disable_gating(self, disable):
        if not self.closed:
            try:
                disable()
                self.emit("gating.expired", {})
            except Exception as exc:
                self.emit("gating.error", {"error": str(exc)})

    def close(self):
        self.closed = True
        for timer in self.timers:
            timer.cancel()
        for _, disable in self.gates.values():
            try:
                disable()
            except Exception:
                pass
        self.gates.clear()
        for pid in list(self.spawned):
            try:
                self.resume(pid)
            except Exception:
                pass
        for session in list(self.sessions.values()):
            try:
                session.detach()
            except Exception:
                pass
        self.sessions.clear()
        self.scripts.clear()
        self.manager.remove_remote_device(self.address)


def main(address: str):
    wire = sys.stdout
    sys.stdout = sys.stderr
    messages = queue.Queue(maxsize=1024)
    dropped = 0

    def writer():
        while (item := messages.get()) is not None:
            try:
                encoded = json.dumps(json_value(item), ensure_ascii=True)
                if len(encoded) > 2 * 1024 * 1024:
                    encoded = json.dumps(
                        {
                            "id": item.get("id"),
                            "error": {
                                "code": "OUTPUT_LIMIT",
                                "message": "Frida result exceeds 2 MiB; chunk it",
                            },
                        }
                    )
                wire.write(encoded + "\n")
                wire.flush()
            except (BrokenPipeError, OSError, ValueError):
                return

    def emit(kind, data):
        nonlocal dropped
        try:
            messages.put_nowait({"event": kind, "data": data, "dropped": dropped})
            dropped = 0
        except queue.Full:
            dropped += 1

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    runtime = None
    try:
        for line in sys.stdin:
            request = json.loads(line)
            try:
                if runtime is None:
                    runtime = FridaRuntime(address, emit)
                result = runtime.dispatch(request["operation"], request.get("params", {}))
                response = {"id": request["id"], "result": result}
            except Exception as exc:
                response = {
                    "id": request["id"],
                    "error": {"code": type(exc).__name__, "message": str(exc)},
                }
            messages.put(response)
            if request["operation"] == "close":
                break
    finally:
        if runtime and not runtime.closed:
            runtime.close()
        messages.put(None)
        thread.join(timeout=2)
