#!/usr/bin/env python3
"""Reproduce the Control Plane route-read and Mesh GOGC A/B from PR #502."""

import argparse
import copy
import json
import re
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager


RUN_LABEL = "qubership-benchmark-run"
CGROUP = """
for file in memory.current memory.peak; do
    printf '%s ' "$file"
    cat "/sys/fs/cgroup/$file"
done
cat /sys/fs/cgroup/cpu.stat /sys/fs/cgroup/memory.events
"""


def parser(description, deployment):
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--context", required=True, help="kubectl context for a dedicated test stack")
    cli.add_argument("--namespace", "-n", required=True, help="namespace containing that stack")
    cli.add_argument("--node", required=True, help="node name for every trial")
    cli.add_argument("--node-hostname", help="kubernetes.io/hostname label if different from --node")
    cli.add_argument("--deployment", default=deployment)
    cli.add_argument("--container", default=deployment)
    return cli


def emit(**data):
    print(json.dumps(data), flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_for(probe, *, seconds, interval, description):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result is not None:
            return result
        time.sleep(interval)
    raise RuntimeError(f"Timed out waiting for {description}")


class Kubernetes:
    def __init__(self, args):
        self.command = ["kubectl", "--context", args.context, "--namespace", args.namespace]

    def run(self, *args, data=None, timeout=40):
        result = subprocess.run(
            [*self.command, *args], input=data, capture_output=True, text=True, timeout=timeout
        )
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"kubectl {args[0]} failed: {detail}")
        return result.stdout

    def get(self, *args):
        return json.loads(self.run("get", *args, "-o", "json"))

    def write(self, verb, obj):
        return self.run(verb, "-f", "-", data=json.dumps(obj))

    def patch(self, resource, operations):
        return json.loads(self.run("patch", resource, "--type=json", "--patch-file=/dev/stdin",
                                   "-o", "json", data=json.dumps(operations)))


MISSING = object()


class ChangedFields:
    """Compare and restore just the fields owned by the benchmark."""

    def __init__(self, kube, resource, original, paths):
        self.kube = kube
        self.resource = resource
        self.uid = original["metadata"]["uid"]
        self.original = {path: self.read(original, path) for path in paths}
        self.expected = self.original
        self.pending = None

    @staticmethod
    def read(obj, path):
        for part in path.split("/")[1:]:
            obj = obj[int(part)] if isinstance(obj, list) else obj.get(part, MISSING)
            if obj is MISSING:
                break
        return obj

    def change(self, values, *, restoring=False):
        live = self.kube.get(self.resource)
        require(live["metadata"]["uid"] == self.uid, f"{self.resource} was replaced")
        current = {path: self.read(live, path) for path in self.original}
        if restoring and current == self.original:
            return False
        require(current == self.expected or (restoring and current == self.pending),
                f"{self.resource} benchmark fields changed externally")
        operations = [{"op": "test", "path": "/metadata/resourceVersion",
                       "value": live["metadata"]["resourceVersion"]}]
        for path, value in values.items():
            if current[path] == value:
                continue
            if value is MISSING:
                operations.append({"op": "remove", "path": path})
            else:
                operations.append({"op": "add", "path": path, "value": value})
        if len(operations) == 1:
            return False
        self.pending = values
        patched = self.kube.patch(self.resource, operations)
        self.expected = values
        self.pending = None
        return patched

    def restore(self):
        if self.expected != self.original or self.pending is not None:
            return self.change(self.original, restoring=True)
        return False


class Deployment:
    def __init__(self, kube, args, fields):
        self.kube = kube
        self.args = args
        self.tag = uuid.uuid4().hex[:12]
        self.resource = f"deployment/{args.deployment}"
        obj = kube.get(self.resource)
        require(obj["spec"].get("replicas", 1) == 1, "The benchmark requires one replica")
        require(not obj["spec"].get("paused"), f"{self.resource} is paused")
        hpas = kube.get("hpa")["items"]
        require(not any(
            hpa["spec"]["scaleTargetRef"]["kind"] == "Deployment"
            and hpa["spec"]["scaleTargetRef"]["name"] == args.deployment for hpa in hpas
        ), f"Disable the HPA targeting {self.resource} before benchmarking")
        self.container_path = "/spec/template/spec/containers"
        containers = ChangedFields.read(obj, self.container_path)
        matches = [container for container in containers if container["name"] == args.container]
        require(len(matches) == 1, f"Could not find container {args.container!r} in {self.resource}")
        self.container = matches[0]
        self.image = None
        self.labels = "/spec/template/metadata/labels"
        self.selector = "/spec/template/spec/nodeSelector"
        self.strategy = "/spec/strategy"
        self.fields = {key: f"{self.container_path}/{containers.index(self.container)}/{key}" for key in fields}
        self.patch = ChangedFields(kube, self.resource, obj, [
            self.labels, self.selector, self.strategy, *self.fields.values()
        ])

    def rollout(self):
        self.kube.run("rollout", "status", self.resource, "--timeout=150s", timeout=160)

    def start(self, trial, **fields):
        marker = f"{self.tag}-{trial}"
        labels = self.patch.original[self.labels]
        require(RUN_LABEL not in labels, f"{self.resource} already has a benchmark label")
        node_selector = self.patch.original[self.selector]
        node_selector = {} if node_selector is MISSING else node_selector
        values = {
            self.strategy: {"type": "Recreate"},
            self.selector: {**node_selector, "kubernetes.io/hostname": self.args.node_hostname or self.args.node},
            self.labels: {**labels, RUN_LABEL: marker},
            **{self.fields[name]: value for name, value in fields.items()},
        }
        started = time.monotonic()
        self.patch.change(values)
        self.rollout()
        ready_seconds = time.monotonic() - started
        pods = self.kube.get("pods", "-l", f"{RUN_LABEL}={marker}")["items"]
        active = [p for p in pods if not p["metadata"].get("deletionTimestamp")]
        require(len(active) == 1, f"Expected one benchmark pod, found {len(active)}")
        pod = active[0]
        require(pod["spec"]["nodeName"] == self.args.node,
                f"Benchmark pod landed on {pod['spec']['nodeName']} instead of {self.args.node}")
        status = self.container_status(pod)
        require(status["ready"] and status["restartCount"] == 0, "Benchmark container did not start cleanly")
        digest = status["imageID"]
        require(bool(digest) and self.image in (None, digest), "Container image changed between trials")
        self.image = digest
        return pod, ready_seconds

    def container_status(self, pod):
        return next(s for s in pod["status"]["containerStatuses"] if s["name"] == self.args.container)

    def verify_running(self, pod):
        live = self.kube.get(f"pod/{pod['metadata']['name']}")
        status = self.container_status(live)
        require(live["metadata"]["uid"] == pod["metadata"]["uid"]
                and status["ready"] and status["restartCount"] == 0,
                "Benchmark container was replaced, restarted, or became unready")

    def exec(self, pod, *command):
        return self.kube.run("exec", pod, "-c", self.args.container, "--", *command)

    def restore(self):
        if self.patch.restore():
            self.rollout()
            emit(event="deployment-restored", deployment=self.args.deployment)


def metrics(output):
    return {key: float(value) for key, value in (line.split() for line in output.splitlines())}


def percentile(samples, fraction):
    ordered = sorted(samples)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def stop(_signum, _frame):
    raise KeyboardInterrupt


def run_cli(benchmark):
    signal.signal(signal.SIGTERM, stop)
    try:
        benchmark()
    except KeyboardInterrupt:
        print("Benchmark interrupted.", file=sys.stderr)
        return 130
    except (RuntimeError, ValueError, KeyError, IndexError, subprocess.SubprocessError, OSError) as exc:
        print(f"Benchmark failed: {exc}", file=sys.stderr)
        return 1
    return 0


# Run the same HTTP workload from either the load pod or the local host.
LOAD_GENERATOR = """
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from time import monotonic
import json
import sys

host, port, path, concurrency, seconds = sys.argv[1:]
port, concurrency, seconds = map(int, (port, concurrency, seconds))
deadline = monotonic() + seconds

def worker():
    samples, errors = [], 0
    connection = HTTPConnection(host, port, timeout=3)
    try:
        while monotonic() < deadline:
            started = monotonic()
            try:
                connection.request("GET", path)
                with connection.getresponse() as response:
                    response.read()
                    if response.status == 200:
                        samples.append((monotonic() - started) * 1000)
                    else:
                        errors += 1
            except (OSError, HTTPException):
                errors += 1
                connection.close()
    finally:
        connection.close()
    return samples, errors

with ThreadPoolExecutor(max_workers=concurrency) as pool:
    results = list(pool.map(lambda _: worker(), range(concurrency)))
samples = sorted(sample for group, _ in results for sample in group)

def percentile(fraction):
    return round(samples[min(len(samples) - 1, int(len(samples) * fraction))], 2) if samples else None

print(json.dumps({
    "target": host, "concurrency": concurrency, "requests": len(samples),
    "errors": sum(count for _, count in results), "rps": round(len(samples) / seconds, 1),
    "p50_ms": percentile(.5), "p95_ms": percentile(.95), "p99_ms": percentile(.99),
}))
"""


class MeshRoute:
    FIELD = "/spec/virtualServices"

    def __init__(self, kube, args, tag):
        self.kube = kube
        self.resource = f"mesh/{args.mesh}"
        obj = kube.get(self.resource)
        self.patch = ChangedFields(kube, self.resource, obj, [self.FIELD])
        self.baseline = self.patch.original[self.FIELD]
        require(isinstance(self.baseline, list), f"{self.resource} needs spec.virtualServices")
        self.variant = copy.deepcopy(self.baseline)
        rules = self.variant[args.virtual_service_index]["routeConfiguration"]["routes"][args.route_index]["rules"]
        require(isinstance(rules, list), "Selected Mesh route needs a rules array")
        rules.append({"match": {"prefix": f"/go-gc-bench-{tag}"}, "prefixRewrite": "/"})
        self.wait(obj["metadata"]["generation"])

    def wait(self, generation):
        def probe():
            obj = self.kube.get(self.resource)
            require(obj["metadata"]["uid"] == self.patch.uid, f"{self.resource} was replaced")
            require(obj["metadata"]["generation"] <= generation, f"{self.resource} changed outside the benchmark")
            status = obj.get("status", {})
            if status.get("observedGeneration") == generation:
                require(status.get("phase") not in {"InvalidConfiguration", "BackingOff"},
                        f"{self.resource} has status {status}")
                if status.get("phase") == "Updated":
                    return True
            return None

        wait_for(probe, seconds=30, interval=.12, description=f"{self.resource} generation {generation}")

    def set(self, variant):
        started = time.monotonic()
        patched = self.patch.change({self.FIELD: self.variant if variant else self.baseline})
        require(patched, f"{self.resource} did not change")
        self.wait(patched["metadata"]["generation"])
        return time.monotonic() - started

    def restore(self):
        patched = self.patch.restore()
        if patched:
            self.wait(patched["metadata"]["generation"])
            emit(event="mesh-restored", mesh=self.resource)


def create_fixture(kube, args, tag, cleanup):
    # Deletion is restricted to this run's label even if the name already exists.
    cleanup.callback(kube.run, "delete", "meshes", "-l", f"{RUN_LABEL}={tag}",
                     "--ignore-not-found", "--timeout=30s")
    kube.write("create", {
        "apiVersion": "core.netcracker.com/v1", "kind": "Mesh", "subKind": "RouteConfiguration",
        "metadata": {"name": args.mesh, "labels": {RUN_LABEL: tag}},
        "spec": {
            "gateways": [args.gateway], "tlsSupported": False,
            "virtualServices": [{
                "name": args.virtual_service, "hosts": ["*"],
                "routeConfiguration": {"version": "v1", "routes": [{
                    "destination": {"cluster": "mesh-test-service", "endpoint": args.fixture_endpoint},
                    "rules": [{"match": {"prefix": "/mesh-test"}, "prefixRewrite": "/"}],
                }]},
            }],
        },
    })


def load_pod(kube, args, name, cleanup):
    # Register first so a create that reaches the API before a client timeout is cleaned up.
    cleanup.callback(kube.run, "delete", f"pod/{name}", "--ignore-not-found", "--timeout=45s", timeout=55)
    kube.write("create", {
        "apiVersion": "v1", "kind": "Pod", "metadata": {"name": name},
        "spec": {
            "automountServiceAccountToken": False, "restartPolicy": "Never",
            "terminationGracePeriodSeconds": 5,
            "nodeSelector": {"kubernetes.io/hostname": args.node_hostname or args.node},
            "containers": [{
                "name": "load", "image": args.load_image, "command": ["sleep", "3600"],
                "resources": {"requests": {"cpu": "500m", "memory": "64Mi"},
                              "limits": {"cpu": "2", "memory": "128Mi"}},
            }],
        },
    })
    kube.run("wait", "--for=condition=Ready", f"pod/{name}", "--timeout=120s", timeout=130)
    require(kube.get(f"pod/{name}")["spec"]["nodeName"] == args.node, "Load pod is on the wrong node")


@contextmanager
def forward_pod(kube, pod, port):
    with tempfile.NamedTemporaryFile() as log, subprocess.Popen(
        [*kube.command, "port-forward", "--address", "127.0.0.1", f"pod/{pod}", f":{port}"],
        stdout=log, stderr=subprocess.STDOUT,
    ) as process:
        try:
            # Use a separate file descriptor so these reads never move kubectl's write position.
            with open(log.name, encoding="utf-8", errors="replace") as reader:
                def local_port():
                    reader.seek(0)
                    output = reader.read()
                    match = re.search(r"^Forwarding from 127\.0\.0\.1:(\d+) -> \d+$", output, re.MULTILINE)
                    if match:
                        return int(match[1])
                    require(process.poll() is None, f"Could not forward to pod/{pod}: {output.strip()}")
                    return None

                assigned = wait_for(local_port, seconds=15, interval=.1, description=f"port-forward to pod/{pod}")
            yield "127.0.0.1", assigned
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def reads(kube, loader, target, args, concurrency, seconds):
    host, port = target
    arguments = (host, str(port), args.read_path, str(concurrency), str(seconds))
    if args.local_client:
        output = subprocess.check_output(
            [sys.executable, "-", *arguments], input=LOAD_GENERATOR, text=True, timeout=seconds + 15
        )
    else:
        output = kube.run("exec", "-i", loader, "-c", "load", "--", "python", "-",
                          *arguments, data=LOAD_GENERATOR)
    return json.loads(output)


def sample(deployment, pod, port):
    command = CGROUP + """
wget -qO- -T 4 "http://127.0.0.1:$1/prometheus" |
    grep -E '^go_(gc_duration_seconds_(count|sum)|gc_gogc_percent|gc_gomemlimit_bytes|sched_gomaxprocs_threads|memstats_alloc_bytes_total) '
"""
    return metrics(deployment.exec(pod, "sh", "-ec", command, "sample", str(port)))


def changes(before, after):
    return {
        "gc_cycles": int(after["go_gc_duration_seconds_count"] - before["go_gc_duration_seconds_count"]),
        "gc_pause_ms": round(1000 * (after["go_gc_duration_seconds_sum"] - before["go_gc_duration_seconds_sum"]), 2),
        "alloc_mib": round((after["go_memstats_alloc_bytes_total"] - before["go_memstats_alloc_bytes_total"]) / 2**20, 2),
        "cpu_s": round((after["usage_usec"] - before["usage_usec"]) / 1e6, 3),
        "throttled_periods": int(after.get("nr_throttled", 0) - before.get("nr_throttled", 0)),
        "periods": int(after.get("nr_periods", 0) - before.get("nr_periods", 0)),
        "peak_mib": round(after["memory.peak"] / 2**20, 2),
        "oom_events": int(after["oom"] - before["oom"]),
    }


def benchmark():
    cli = parser(__doc__, "control-plane")
    cli.add_argument("--mesh", default="mesh-test-routes", help="dedicated Routes Mesh fixture")
    cli.add_argument("--virtual-service-index", type=int, default=0, help="index in the Mesh virtualServices array")
    cli.add_argument("--route-index", type=int, default=0, help="index in the selected routeConfiguration.routes array")
    cli.add_argument("--create-fixture", action="store_true", help="create and remove a dedicated RouteConfiguration Mesh")
    cli.add_argument("--fixture-endpoint", default="http://mesh-test-service:8080")
    cli.add_argument("--gateway", default="public-gateway-service")
    cli.add_argument("--virtual-service", default="public-gateway-service")
    cli.add_argument("--read-path", help="defaults to /api/v3/routes/GATEWAY/VIRTUAL_SERVICE")
    cli.add_argument("--port", type=int, default=8080, help="Control Plane HTTP and metrics port")
    cli.add_argument("--load-image", default="python:3.13-alpine")
    cli.add_argument("--local-client", action="store_true", help="send HTTP load from this host through a localhost port-forward")
    args = cli.parse_args()
    if args.virtual_service_index < 0 or args.route_index < 0 or not 1 <= args.port <= 65535:
        cli.error("Mesh indices must be nonnegative and port must be in 1–65535")
    args.read_path = args.read_path or f"/api/v3/routes/{args.gateway}/{args.virtual_service}"
    kube = Kubernetes(args)
    deployment = Deployment(kube, args, ("env",))
    limits = deployment.container.get("resources", {}).get("limits", {})
    require(limits.get("cpu") in {"2", "2000m"} and limits.get("memory") in {"256Mi", "262144Ki", "268435456"},
            "Set Control Plane limits to 2 CPU and 256 MiB to match PR #502")
    loader = f"go-gc-bench-{deployment.tag}"
    deployment.rollout()
    emit(event="start", run=deployment.tag, context=args.context, namespace=args.namespace,
         node=args.node, limits=limits, mesh=args.mesh, read_path=args.read_path,
         clients=16, read_seconds=20, mesh_updates=8,
         client="local-port-forward" if args.local_client else "in-cluster")

    with ExitStack() as cleanup:
        if args.create_fixture:
            create_fixture(kube, args, deployment.tag, cleanup)
        mesh = MeshRoute(kube, args, deployment.tag)
        if not args.local_client:
            load_pod(kube, args, loader, cleanup)
        cleanup.callback(deployment.restore)
        cleanup.callback(mesh.restore)
        for trial, gogc in enumerate((20, 100, 100, 20), 1):
            env = list(deployment.container.get("env", []))
            value = {"name": "GOGC", "value": str(gogc)}
            index = next((i for i, entry in enumerate(env) if entry["name"] == "GOGC"), len(env))
            env[index:index + 1] = [value]
            pod, _ = deployment.start(trial, env=env)
            name, ip = pod["metadata"]["name"], pod["status"]["podIP"]
            with ExitStack() as trial_cleanup:
                target = (ip, args.port)
                if args.local_client:
                    target = trial_cleanup.enter_context(forward_pod(kube, name, args.port))
                warmup = reads(kube, loader, target, args, 8, 6)
                require(warmup["requests"] and warmup["errors"] == 0, f"Route-read warmup failed: {warmup}")
                before = sample(deployment, name, args.port)
                require(before["go_gc_gogc_percent"] == gogc, "Effective GOGC differs from the trial setting")
                require(before["go_sched_gomaxprocs_threads"] == 2, "Expected effective GOMAXPROCS=2")
                require(abs(before["go_gc_gomemlimit_bytes"] - .9 * 256 * 2**20) < 100,
                        "Expected the effective GOMEMLIMIT to be 90% of the 256 MiB container limit")
                report = reads(kube, loader, target, args, 16, 20)
                after = sample(deployment, name, args.port)
            require(report["requests"] and report["errors"] == 0, f"Route-read trial failed: {report}")
            read_metrics = changes(before, after)
            read_metrics["cpu_ms_per_request"] = round(
                (after["usage_usec"] - before["usage_usec"]) / (1000 * report["requests"]), 3
            )
            timings = [mesh.set(i % 2 == 0) for i in range(8)]
            route_metrics = changes(after, sample(deployment, name, args.port))
            deployment.verify_running(pod)
            emit(trial=trial, gogc=gogc, node=args.node, image=deployment.image,
                 reads=report, read_metrics=read_metrics, route_metrics=route_metrics,
                 route_median_s=round(statistics.median(timings), 3),
                 route_p95_s=round(percentile(timings, .95), 3))
            require(read_metrics["oom_events"] + route_metrics["oom_events"] == 0,
                    "Control Plane hit the cgroup memory limit")


if __name__ == "__main__":
    sys.exit(run_cli(benchmark))
