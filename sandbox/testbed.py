#!/usr/bin/env python3
"""AUTON Genesis 多 Agent 沙箱测试床。

为每个 agent 分配隔离的运行目录与端口段，按文档承诺的逻辑拉起节点并断言其行为。
仅使用标准库，与仓库 "Python 3.11+ / standard library only" 的约束一致。

命令:
    python3 sandbox/testbed.py up --agents alpha,beta,gamma [--topology chain|star|isolated]
    python3 sandbox/testbed.py status
    python3 sandbox/testbed.py down
    python3 sandbox/testbed.py scenarios
    python3 sandbox/testbed.py run --scenario transitive [--keep-logs]
    python3 sandbox/testbed.py run-all [--keep-logs]

端口一律动态分配，避免与机器上已有进程（例如常驻的 8765）冲突。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_ROOT = REPO_ROOT / "sandbox" / "run"
SCENARIO_ROOT = RUN_ROOT / "_scenarios"
PYTHON = sys.executable
HOST = "127.0.0.1"


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


def port_open(port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_until(fn: Callable[[], bool], timeout: float, interval: float = 0.25) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return fn()


def api_get(port: int, path: str = "/peers", timeout: float = 3.0) -> dict:
    url = f"http://{HOST}:{port}{path}"
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_raw(port: int, path: str = "/", timeout: float = 3.0) -> tuple[int, bytes]:
    url = f"http://{HOST}:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


# --------------------------------------------------------------------------
# 节点
# --------------------------------------------------------------------------

@dataclass
class Node:
    """一个 agent 拥有的独立节点进程。"""

    name: str
    run_dir: Path
    ttl: int = 900
    max_peers: int = 128
    seeds: list[str] = field(default_factory=list)
    tcp: int = field(default_factory=free_port)
    api: int = field(default_factory=free_port)
    proc: subprocess.Popen | None = None

    # -- 生命周期 ----------------------------------------------------------
    def start(self, wait: bool = True) -> "Node":
        self.run_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            PYTHON, "-u", "-m", "auton_discovery",
            "--listen", f"{HOST}:{self.tcp}",
            "--advertise", f"{HOST}:{self.tcp}",
            "--api", f"{HOST}:{self.api}",
            "--ttl", str(self.ttl),
            "--max-peers", str(self.max_peers),
        ]
        for seed in self.seeds:
            cmd += ["--seed", seed]
        log = open(self.run_dir / "node.log", "wb")
        self._log = log
        self.proc = subprocess.Popen(
            cmd, cwd=REPO_ROOT, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        (self.run_dir / "pid").write_text(str(self.proc.pid))
        if wait:
            self.wait_ready()
        return self

    def wait_ready(self, timeout: float = 10.0) -> None:
        def ready() -> bool:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(
                    f"节点 {self.name} 启动即退出:\n{self.log_tail()}"
                )
            return port_open(self.tcp) and port_open(self.api)

        if not wait_until(ready, timeout):
            raise RuntimeError(f"节点 {self.name} 在 {timeout}s 内未就绪:\n{self.log_tail()}")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        log = getattr(self, "_log", None)
        if log is not None:
            log.close()

    # -- 观测 --------------------------------------------------------------
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def peers(self) -> list[dict]:
        return api_get(self.api, "/peers")["peers"]

    def peer_ids(self) -> set[str]:
        return {p["node_id"] for p in self.peers()}

    def node_id(self) -> str:
        return api_get(self.api, "/peers")["node_id"]

    @property
    def endpoint(self) -> str:
        return f"{HOST}:{self.tcp}"

    def log_tail(self, lines: int = 20) -> str:
        path = self.run_dir / "node.log"
        if not path.exists():
            return "(no log)"
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])

    # -- 注入 --------------------------------------------------------------
    def inject(self, payload: bytes, read: bool = True) -> bytes:
        """向节点的发现端口写入原始字节，模拟一个对等节点或畸形输入。"""
        with socket.create_connection((HOST, self.tcp), timeout=3) as sock:
            sock.sendall(payload)
            if not read:
                return b""
            sock.settimeout(0.6)
            chunks = []
            try:
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            except (socket.timeout, OSError):
                pass
            return b"".join(chunks)


def hello_payload(node_id: str, endpoint: str, protocol: str = "auton-discovery/0.1",
                  peers: list[dict] | None = None) -> bytes:
    msg: dict = {"type": "HELLO", "protocol": protocol, "node_id": node_id, "endpoint": endpoint}
    if peers:
        msg["peers"] = peers
    return (json.dumps(msg) + "\n").encode()


# --------------------------------------------------------------------------
# 断言
# --------------------------------------------------------------------------

@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    observed: bool = False   # True 表示只记录观察结果，不参与通过/失败判定


def check(name: str, ok: bool, detail: str = "") -> Check:
    return Check(name, ok, detail)


def observe(name: str, detail: str) -> Check:
    return Check(name, True, detail, observed=True)


# --------------------------------------------------------------------------
# 场景
# --------------------------------------------------------------------------

def _mk(name: str, scenario: str, **kwargs) -> Node:
    return Node(name=name, run_dir=SCENARIO_ROOT / scenario / name, **kwargs)


def scenario_pairwise(_: object) -> list[Check]:
    """一个节点主动 seed 另一个节点：双方都应互相看见。"""
    checks: list[Check] = []
    a = _mk("node-a", "pairwise")
    b = _mk("node-b", "pairwise")
    try:
        a.start()
        b.seeds = [a.endpoint]
        b.start()
        ok = wait_until(lambda: a.node_id() in b.peer_ids(), 8)
        checks.append(check("B 主动 seed A 后能看到 A", ok, f"B.peers={sorted(b.peer_ids())}"))
        ok = wait_until(lambda: b.node_id() in a.peer_ids(), 8)
        checks.append(check("A 被入站连接后能看到 B", ok, f"A.peers={sorted(a.peer_ids())}"))
        checks.append(check("双方 peer 表互不包含自己", a.node_id() not in a.peer_ids() and b.node_id() not in b.peer_ids()))
    finally:
        a.stop()
        b.stop()
    return checks


def scenario_transitive(_: object) -> list[Check]:
    """A<-B<-C 链式 seed：C 与 A 无直连，A 应在引导循环后通过 peer 交换发现 C。"""
    checks: list[Check] = []
    a = _mk("node-a", "transitive")
    b = _mk("node-b", "transitive")
    c = _mk("node-c", "transitive")
    try:
        a.start()
        b.seeds = [a.endpoint]
        b.start()
        c.seeds = [b.endpoint]
        c.start()
        wait_until(lambda: b.node_id() in a.peer_ids(), 10)
        checks.append(check("C 直接能看到 A（经 B 的 PEERS 列表）",
                            wait_until(lambda: a.node_id() in c.peer_ids(), 10),
                            f"C.peers={sorted(c.peer_ids())[:3]}"))
        started = time.time()
        ok = wait_until(lambda: c.node_id() in a.peer_ids(), 35, interval=0.5)
        checks.append(check("A 传递发现 C（15s 引导循环内）", ok,
                            f"耗时 {time.time() - started:.1f}s，A.peers 数量={len(a.peer_ids())}"))
        full = {a.node_id(), b.node_id(), c.node_id()}
        views = {n.name: n.peer_ids() | {n.node_id()} for n in (a, b, c)}
        checks.append(check("三节点收敛到同一全网视图", all(v == full for v in views.values()),
                            ", ".join(f"{k}={len(v)}" for k, v in views.items())))
    finally:
        a.stop()
        b.stop()
        c.stop()
    return checks


def scenario_isolated(_: object) -> list[Check]:
    """全部节点不带 seed：节点健康存活，但 peer 表恒为空（无法自举）。"""
    checks: list[Check] = []
    nodes = [_mk(f"node-{i}", "isolated") for i in ("a", "b", "c")]
    try:
        for n in nodes:
            n.start()
        time.sleep(18)  # 跨过一个 15s 引导循环
        for n in nodes:
            checks.append(check(f"{n.name} 无 seed 时 peer 表为空", n.peers() == [], f"peers={n.peers()}"))
        checks.append(check("无 seed 的节点仍在监听并可被入站点亮", all(port_open(n.tcp) for n in nodes)))
        probe = _mk("node-d", "isolated", seeds=[nodes[0].endpoint])
        probe.start()
        try:
            checks.append(check("加入带 seed 的节点后，被指向节点点亮",
                                wait_until(lambda: probe.node_id() in nodes[0].peer_ids(), 8)))
            checks.append(check("未参与连接的节点仍保持空表（知识只沿连接边传播）",
                                nodes[1].peers() == [], f"peers={nodes[1].peers()}"))
        finally:
            probe.stop()
    finally:
        for n in nodes:
            n.stop()
    return checks


def scenario_dead_seed(_: object) -> list[Check]:
    """seed 指向无人监听的端口：节点必须正常启动、不崩溃、表保持为空。"""
    checks: list[Check] = []
    dead = free_port()
    a = _mk("node-a", "dead-seed", seeds=[f"{HOST}:{dead}"])
    try:
        a.start()
        time.sleep(2)
        checks.append(check("seed 不可达时节点仍存活", a.alive()))
        checks.append(check("不可达 seed 不进入 peer 表", a.peers() == [], f"peers={a.peers()}"))
        checks.append(check("本地 API 仍可用", api_get(a.api)["node_id"] == a.node_id()))
    finally:
        a.stop()
    return checks


def scenario_ttl(_: object) -> list[Check]:
    """TTL 过期：注入一个假对等节点，超过 ttl 后必须被本地清理。"""
    checks: list[Check] = []
    a = _mk("node-a", "ttl", ttl=2)
    try:
        a.start()
        a.inject(hello_payload("fake-ttl-peer", "127.0.0.1:9"))
        checks.append(check("注入的对等节点先进入 peer 表",
                            wait_until(lambda: "fake-ttl-peer" in a.peer_ids(), 3),
                            f"peers={sorted(a.peer_ids())}"))
        time.sleep(3.2)
        checks.append(check("超过 ttl=2s 后该对等节点被清理", a.peers() == [], f"peers={a.peers()}"))
        checks.append(check("清理后节点仍存活", a.alive()))
    finally:
        a.stop()
    return checks


def scenario_capacity(_: object) -> list[Check]:
    """peer 表本地有界：--max-peers 3 时注入 6 个对等节点，表长不得超过 3。"""
    checks: list[Check] = []
    a = _mk("node-a", "capacity", max_peers=3)
    try:
        a.start()
        for i in range(6):
            a.inject(hello_payload(f"fake-{i}", f"127.0.0.1:{20000 + i}"))
            time.sleep(0.05)
        peers = a.peers()
        checks.append(check("peer 表被裁剪到 max_peers=3", len(peers) == 3, f"len={len(peers)}"))
        checks.append(check("保留的是最近活跃的节点",
                            {p["node_id"] for p in peers} == {"fake-3", "fake-4", "fake-5"},
                            f"ids={sorted(p['node_id'] for p in peers)}"))
    finally:
        a.stop()
    return checks


def scenario_malformed(_: object) -> list[Check]:
    """畸形输入：非 JSON、未知类型、超长行、超长字段都不得破坏节点。"""
    checks: list[Check] = []
    a = _mk("node-a", "malformed")
    try:
        a.start()
        a.inject(b"this is not json\n")
        a.inject(b'{"type":"WAT","node_id":"x","endpoint":"127.0.0.1:1"}\n')
        a.inject(b'{"type":"HELLO","node_id":"' + b"a" * (17 * 1024) + b'","endpoint":"127.0.0.1:2"}\n')
        a.inject(b'{"type":"HELLO","node_id":"bad-endpoint","endpoint":"not-an-endpoint"}\n')
        a.inject(b'{"type":"HELLO","node_id":"bad-endpoint-2","endpoint":"127.0.0.1"}\n')
        time.sleep(0.6)
        checks.append(check("畸形输入后节点仍存活", a.alive()))
        checks.append(check("畸形输入未污染 peer 表", a.peers() == [], f"peers={a.peers()}"))

        resp = a.inject(hello_payload("proto-mismatch", "127.0.0.1:7", protocol="auton-discovery/9.9"))
        accepted = "proto-mismatch" in a.peer_ids()
        checks.append(observe(
            "协议版本不匹配的 HELLO",
            f"platform 行为：{'接受' if accepted else '拒绝'}（文档未规定版本校验）；响应 {len(resp)} 字节",
        ))
    finally:
        a.stop()
    return checks


SCENARIOS: dict[str, Callable[[object], list[Check]]] = {
    "pairwise": scenario_pairwise,
    "transitive": scenario_transitive,
    "isolated": scenario_isolated,
    "dead-seed": scenario_dead_seed,
    "ttl": scenario_ttl,
    "capacity": scenario_capacity,
    "malformed": scenario_malformed,
}


# --------------------------------------------------------------------------
# 报告
# --------------------------------------------------------------------------

def print_checks(scenario: str, checks: list[Check]) -> None:
    print(f"\n[{scenario}]")
    for c in checks:
        tag = "OBS " if c.observed else ("PASS" if c.ok else "FAIL")
        detail = f"  — {c.detail}" if c.detail else ""
        print(f"  {tag}  {c.name}{detail}")


def run_scenarios(names: list[str], keep_logs: bool) -> int:
    SCENARIO_ROOT.mkdir(parents=True, exist_ok=True)
    report: dict = {"scenarios": [], "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    total = passed = 0
    rows: list[tuple[str, str, str]] = []

    for name in names:
        if name not in SCENARIOS:
            print(f"未知场景: {name}", file=sys.stderr)
            return 2
        if not keep_logs:
            shutil.rmtree(SCENARIO_ROOT / name, ignore_errors=True)
        started = time.time()
        try:
            checks = SCENARIOS[name](None)
        except Exception as exc:  # 场景自身失败也要计入报告
            checks = [check(f"场景执行异常: {exc}", False)]
        elapsed = time.time() - started
        print_checks(name, checks)
        local_total = len([c for c in checks if not c.observed])
        local_pass = len([c for c in checks if not c.observed and c.ok])
        total += local_total
        passed += local_pass
        status = "PASS" if local_pass == local_total else "FAIL"
        rows.append((name, f"{local_pass}/{local_total}", f"{status}  {elapsed:.1f}s"))
        report["scenarios"].append({
            "name": name, "elapsed": round(elapsed, 1),
            "checks": [{"name": c.name, "ok": c.ok, "observed": c.observed, "detail": c.detail} for c in checks],
        })

    width = max(len(r[0]) for r in rows) + 2
    print("\n" + "=" * (width + 26))
    print(f"{'场景':<{width}}{'通过':<8}{'结果'}")
    print("-" * (width + 26))
    for name, ratio, status in rows:
        print(f"{name:<{width}}{ratio:<8}{status}")
    print("-" * (width + 26))
    verdict = "ALL PASS" if passed == total else "HAS FAILURES"
    print(f"总计 {passed}/{total} 断言通过 — {verdict}")
    print("=" * (width + 26))

    report["total"] = total
    report["passed"] = passed
    report["verdict"] = verdict
    (RUN_ROOT / "last_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"报告: {RUN_ROOT / 'last_report.json'}")
    return 0 if passed == total else 1


# --------------------------------------------------------------------------
# 多 agent 环境
# --------------------------------------------------------------------------

def cmd_up(args: argparse.Namespace) -> int:
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    if not agents:
        print("--agents 不能为空", file=sys.stderr)
        return 2
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    nodes: list[Node] = []
    for i, name in enumerate(agents):
        node = Node(name=name, run_dir=RUN_ROOT / name)
        if args.topology == "star" and i > 0:
            node.seeds = [f"{HOST}:{nodes[0].tcp}"]
        elif args.topology == "chain" and i > 0:
            node.seeds = [f"{HOST}:{nodes[i - 1].tcp}"]
        node.start()
        (node.run_dir / "work").mkdir(exist_ok=True)
        nodes.append(node)

    time.sleep(max(1.0, args.settle))
    print(f"\n拓扑: {args.topology}    节点数: {len(nodes)}\n")
    header = f"{'agent':<14}{'node_id':<38}{'p2p':<18}{'api':<26}{'peers'}"
    print(header)
    print("-" * len(header))
    for node in nodes:
        env = {
            "agent": node.name,
            "run_dir": str(node.run_dir),
            "work_dir": str(node.run_dir / "work"),
            "pid": node.proc.pid,
            "node_id": node.node_id(),
            "listen": node.endpoint,
            "advertise": node.endpoint,
            "api": f"http://{HOST}:{node.api}",
            "seeds": node.seeds,
            "ttl": node.ttl,
            "max_peers": node.max_peers,
        }
        (node.run_dir / "env.json").write_text(json.dumps(env, ensure_ascii=False, indent=2))
        print(f"{node.name:<14}{env['node_id']:<38}{node.endpoint:<18}{env['api']:<26}{len(node.peers())}")
    print(f"\n每个 agent 的独立目录: {RUN_ROOT}/<agent>/（env.json / node.log / work/ / pid）")
    print("停止全部节点: python3 sandbox/testbed.py down")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    entries = sorted(p for p in RUN_ROOT.glob("*/env.json"))
    if not entries:
        print("没有正在运行的 agent 环境")
        return 0
    header = f"{'agent':<14}{'api':<26}{'alive':<8}{'peers'}"
    print(header)
    print("-" * len(header))
    for path in entries:
        env = json.loads(path.read_text())
        try:
            data = api_get(int(env["api"].rsplit(":", 1)[1]))
            print(f"{env['agent']:<14}{env['api']:<26}{'yes':<8}{len(data['peers'])}")
        except Exception:
            print(f"{env['agent']:<14}{env['api']:<26}{'no':<8}-")
    return 0


def cmd_down(_: argparse.Namespace) -> int:
    stopped = 0
    for pid_file in RUN_ROOT.glob("*/pid"):
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGTERM)
            stopped += 1
        except (ProcessLookupError, ValueError):
            pass
        except PermissionError:
            pass
        pid_file.unlink(missing_ok=True)
    print(f"已停止 {stopped} 个节点")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AUTON Genesis 多 Agent 沙箱测试床")
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("up", help="为多个 agent 拉起隔离节点")
    up.add_argument("--agents", required=True, help="逗号分隔的 agent 名称，例如 alpha,beta,gamma")
    up.add_argument("--topology", choices=["chain", "star", "isolated"], default="chain")
    up.add_argument("--settle", type=float, default=2.0, help="等待节点互相发现的时间（秒）")
    up.set_defaults(func=cmd_up)

    status = sub.add_parser("status", help="查看各 agent 节点状态")
    status.set_defaults(func=cmd_status)

    down = sub.add_parser("down", help="停止全部 agent 节点")
    down.set_defaults(func=cmd_down)

    scenarios = sub.add_parser("scenarios", help="列出场景")
    scenarios.set_defaults(func=lambda _: (print("\n".join(f"- {n}" for n in SCENARIOS)) or 0))

    run = sub.add_parser("run", help="运行单个场景")
    run.add_argument("--scenario", required=True, choices=list(SCENARIOS))
    run.add_argument("--keep-logs", action="store_true", help="保留上一次场景运行目录")
    run.set_defaults(func=lambda a: run_scenarios([a.scenario], a.keep_logs))

    run_all = sub.add_parser("run-all", help="运行全部场景并汇总")
    run_all.add_argument("--keep-logs", action="store_true")
    run_all.set_defaults(func=lambda a: run_scenarios(list(SCENARIOS), a.keep_logs))
    return parser


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
