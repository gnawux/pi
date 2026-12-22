# Verify Kata health and run pi-env in a Kata container over the stock agent API.
import json
import os
import secrets
import socket
import struct
import sys
from pathlib import Path


def varint(value):
    result = bytearray()
    while value >= 128:
        result.append((value & 0x7f) | 0x80)
        value >>= 7
    result.append(value)
    return bytes(result)


def number(field, value):
    return varint(field << 3) + varint(value)


def blob(field, value):
    if isinstance(value, str):
        value = value.encode()
    return varint((field << 3) | 2) + varint(len(value)) + value


def fields(message):
    # The replies used by this probe contain varints and length-delimited fields.
    def read_varint(offset):
        value = 0
        for shift in range(0, 70, 7):
            byte = message[offset]
            offset += 1
            value |= (byte & 0x7f) << shift
            if byte < 128:
                return value, offset
        raise ValueError("overlong protobuf varint")

    result = {}
    offset = 0
    while offset < len(message):
        tag, offset = read_varint(offset)
        value, offset = read_varint(offset)
        if tag & 7 == 2:
            end = offset + value
            if end > len(message):
                raise ValueError("short protobuf message")
            value, offset = message[offset:end], end
        elif tag & 7 != 0:
            raise ValueError(f"unsupported protobuf field tag {tag}")
        result[tag >> 3] = value
    return result


class Kata:
    def __init__(self, connection):
        self.connection = connection
        self.stream = -1

    def rpc(self, method, payload=b"", service="grpc.AgentService"):
        self.stream += 2
        request = blob(1, service) + blob(2, method) + blob(3, payload) + number(4, 4_000_000_000)
        self.connection.sendall(struct.pack(">IIBB", len(request), self.stream, 1, 0) + request)
        size, stream, kind, _flags = struct.unpack(">IIBB", self.read_exactly(10))
        if stream != self.stream or kind != 2 or size > 4 * 1024 * 1024:
            raise ValueError(f"invalid ttrpc reply for {method}")
        reply = fields(self.read_exactly(size))
        status = fields(reply.get(1, b""))
        if status.get(1, 0) != 0:
            raise RuntimeError(f"{method}: {status}")
        return reply.get(2, b"")

    def read_exactly(self, count):
        data = bytearray()
        while len(data) < count:
            part = self.connection.recv(count - len(data))
            if not part:
                raise EOFError("Kata agent closed the vsock stream")
            data.extend(part)
        return bytes(data)

    def copy(self, path, data, mode):
        prefix = blob(1, path) + number(2, len(data)) + number(3, mode) + number(4, 0o755)
        chunk_size = 256 * 1024
        for offset in range(0, len(data), chunk_size):
            self.rpc("CopyFile", prefix + number(7, offset) + blob(8, data[offset:offset + chunk_size]))


class PiEnv:
    def __init__(self, kata, process, token):
        self.kata = kata
        self.process = process
        self.buffer = bytearray()
        self.next_id = 0
        self.expect(f"PI-ENV {token}\n".encode())

    def read(self, count):
        while len(self.buffer) < count:
            output = fields(self.kata.rpc("ReadStdout", self.process + number(3, 4096))).get(1, b"")
            if not output:
                raise EOFError("pi-env closed stdout")
            self.buffer.extend(output)
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        return result

    def expect(self, marker):
        if self.read(len(marker)) != marker:
            raise ValueError("unexpected pi-env sync line")

    def request(self, operation, payload=b"", **params):
        self.next_id += 1
        metadata = json.dumps({"op": operation, **params}).encode()
        frame_size = 9 + len(metadata) + len(payload)
        message = struct.pack(">IBII", frame_size, 1, self.next_id, len(metadata)) + metadata + payload
        written = fields(self.kata.rpc("WriteStdin", self.process + blob(3, message))).get(1, 0)
        if written != len(message):
            raise ValueError("short write to pi-env stdin")
        events = []
        while True:
            size, kind, request, json_size = struct.unpack(">IBII", self.read(13))
            if not 9 <= size <= 16 * 1024 * 1024 or json_size > size - 9:
                raise ValueError("invalid pi-env frame length")
            meta = json.loads(self.read(json_size))
            data = self.read(size - 9 - json_size)
            if kind == 6 and request == 0:
                continue
            if request != self.next_id:
                raise ValueError(f"unexpected pi-env request id {request}")
            if kind == 4:
                events.append((meta, data))
            elif kind == 2:
                return meta, data, events
            else:
                raise RuntimeError(f"pi-env {operation}: {meta}")

    def read_file(self, path, length):
        opened, _, _ = self.request("open", path=path, noFollow=True)
        handle = opened["handle"]
        _, data, _ = self.request("pread", handle=handle, offset=0, length=length)
        self.request("close", handle=handle)
        return data


def start_container(kata, binary, arguments, uid):
    container_id = "probe"
    root = f"/run/kata-containers/shared/containers/{container_id}/rootfs"
    executable = "/probe"
    fixture = b"kata-fixture\x00\xff"
    kata.copy(root + executable, binary.read_bytes(), 0o755)
    kata.copy(root + "/workspace/input.bin", fixture, 0o644)
    kata.copy(root + "/tmp/.keep", b"\n", 0o644)

    user = number(1, uid) + number(2, uid)
    process = blob(3, user) + b"".join(blob(4, argument) for argument in [executable, *arguments])
    process += blob(5, "HOME=/tmp") + blob(5, "TMPDIR=/tmp") + blob(6, "/workspace") + blob(7, b"") + number(9, 1)
    linux = b"".join(blob(6, blob(1, namespace)) for namespace in ("mount", "pid", "ipc", "uts", "network"))
    proc_mount = blob(1, "/proc") + blob(2, "proc") + blob(3, "proc")
    dev_mount = blob(1, "/dev") + blob(2, "tmpfs") + blob(3, "tmpfs")
    pts_mount = blob(1, "/dev/pts") + blob(2, "devpts") + blob(3, "devpts")
    pts_mount += blob(4, "newinstance") + blob(4, "ptmxmode=0666")
    spec = blob(1, "1.0.2") + blob(2, process) + blob(3, blob(1, root))
    spec += blob(5, proc_mount) + blob(5, dev_mount) + blob(5, pts_mount) + blob(8, linux)
    container = blob(1, container_id)
    kata.rpc("CreateContainer", container + blob(6, spec))
    kata.rpc("StartContainer", container)
    return container, container + blob(2, container_id), fixture


def wait_and_remove(kata, container, process):
    result = fields(kata.rpc("WaitProcess", process))
    if result.get(1, 0) != 0:
        raise RuntimeError(f"guest process exited with status {result[1]}")
    kata.rpc("RemoveContainer", container)
    print("Kata container exited and was removed", file=sys.stderr)


def probe_pi_env(kata, binary):
    token = secrets.token_hex(8)
    container, process, fixture = start_container(kata, binary, ["serve", "--token", token], uid=0)
    pi = PiEnv(kata, process, token)
    hello, _, _ = pi.request("hello", protocol=1)
    assert (hello["os"], hello["arch"], hello["cwd"]) == ("linux", "aarch64", "/workspace"), hello
    print("pi-env hello:", hello["version"], hello["os"], hello["arch"], hello["cwd"], file=sys.stderr)

    assert pi.read_file("/workspace/input.bin", len(fixture)) == fixture
    generated = b"\xff\x00from-guest\n"
    pi.request("write", payload=generated, path="/workspace/output.bin")
    assert pi.read_file("/workspace/output.bin", len(generated)) == generated
    print("Kata CopyFile and pi-env binary write/read: passed", file=sys.stderr)

    result, _, output = pi.request(
        "exec", argv=["/probe", "paths", "--json"], cwd="/workspace",
        env={"HOME": "/tmp"}, inheritEnv=False,
    )
    assert result["exitCode"] == 0, result
    captured = b"".join(data for meta, data in output if meta.get("stream") == "stdout")
    assert json.loads(captured), captured
    print("pi-env exec over Kata stdin/stdout: passed", file=sys.stderr)
    kata.rpc("CloseStdin", process)
    wait_and_remove(kata, container, process)


def probe_vsock(kata, binary, probe_id):
    container, process, _ = start_container(kata, binary, [probe_id], uid=65534)
    for method in ("ReadStdout", "ReadStderr"):
        request = process + number(3, 4096)
        while output := fields(kata.rpc(method, request)).get(1, b""):
            sys.stderr.buffer.write(output)
            sys.stderr.buffer.flush()
    wait_and_remove(kata, container, process)


def main(binary, probe, *probe_args):
    session_id = "kata-macos-lab"
    # The signed VZ launcher owns the vsock connection and passes it as stdin.
    with socket.socket(fileno=os.dup(sys.stdin.fileno())) as connection:
        connection.settimeout(7)
        kata = Kata(connection)
        health = fields(kata.rpc("Check", service="grpc.Health"))
        assert health[1] == 1, health
        version = fields(kata.rpc("Version", service="grpc.Health"))
        print("Kata grpc.Health: SERVING", version[2].decode(), version[1].decode(), file=sys.stderr)

        kata.rpc("CreateSandbox", blob(1, session_id) + blob(5, session_id))
        probe(kata, binary, *probe_args)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        main(Path(sys.argv[1]), probe_pi_env)
    elif len(sys.argv) == 4 and sys.argv[1] == "--vsock":
        main(Path(sys.argv[2]), probe_vsock, sys.argv[3])
    else:
        raise SystemExit("usage: kata_probe.py PI_ENV_BINARY | kata_probe.py --vsock GUEST_BINARY PROBE_ID")
