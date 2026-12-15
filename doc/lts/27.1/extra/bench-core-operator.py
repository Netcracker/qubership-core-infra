#!/usr/bin/env python3
"""Reproduce the production JVM A/B from Core Operator PR #243."""

import concurrent.futures
import math
import re
import statistics
import argparse
import json
import signal
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack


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


# Production MEM_ARGS from the base and head of PR #243.
FLAGS = {
    "before": (
        "-Xms8m -Xmx96m -Xss256k -XX:MetaspaceSize=128m -XX:MaxMetaspaceSize=128m "
        "-XX:MaxDirectMemorySize=10M -XX:ReservedCodeCacheSize=20M "
        "-XX:CompressedClassSpaceSize=32M -XX:MinMetaspaceExpansion=1M "
        "-XX:MaxMetaspaceExpansion=8M -XX:CodeCacheExpansionSize=256k "
        "-XX:MinHeapFreeRatio=20 -XX:MaxHeapFreeRatio=40 -XX:GCTimeRatio=4 "
        "-XX:AdaptiveSizePolicyWeight=90"
    ),
    "after": (
        "-XX:+UseSerialGC -Xms32m -Xmx96m -Xss256k "
        "-XX:MetaspaceSize=64m -XX:MaxMetaspaceSize=128m -XX:CompressedClassSpaceSize=32m "
        "-XX:MinMetaspaceExpansion=1m -XX:MaxMetaspaceExpansion=8m "
        "-XX:MaxDirectMemorySize=10m -XX:ReservedCodeCacheSize=32m -XX:CodeCacheExpansionSize=256k "
        "-XX:MinHeapFreeRatio=20 -XX:MaxHeapFreeRatio=40"
    ),
}
COUNT = 100
WRITERS = 8
GC_PAUSE = re.compile(r"Pause [^\n]* ([0-9.]+)ms")


class MeshBatch:
    def __init__(self, kube, args, tag):
        self.kube = kube
        self.args = args
        self.tag = tag
        self.selector = f"{RUN_LABEL}={tag}"

    def resources(self, revision):
        return [{
            "apiVersion": "core.netcracker.com/v1",
            "kind": "Mesh",
            "metadata": {
                "name": f"jvm-bench-{self.tag}-{i:03}",
                "namespace": self.args.namespace,
                "labels": {RUN_LABEL: self.tag, "app.kubernetes.io/name": "mesh-test"},
            },
            "subKind": "RoutesDrop",
            "spec": {"entities": [{
                "gateways": [self.args.gateway],
                "virtualService": self.args.virtual_service,
                "version": self.args.route_version,
                "routes": [{"prefix": f"/jvm-bench-{self.tag}-{i:03}-{revision}"}],
            }]},
        } for i in range(COUNT)]

    def apply(self, resources):
        self.kube.write("apply", {"apiVersion": "v1", "kind": "List", "items": resources})

    def complete(self, generation, started):
        finished = {}

        def check():
            for item in self.kube.get("meshes", "-l", self.selector)["items"]:
                name = item["metadata"]["name"]
                status = item.get("status", {})
                if item["metadata"]["generation"] != generation:
                    continue
                require(status.get("phase") not in {"InvalidConfiguration", "BackingOff"},
                        f"Mesh {name} has status {status}")
                if status.get("observedGeneration") == generation and status.get("phase") == "Updated":
                    finished.setdefault(name, time.monotonic() - started)
            return list(finished.values()) if len(finished) == COUNT else None

        return wait_for(check, seconds=90, interval=.15,
                        description=f"Mesh batch generation {generation} ({COUNT} resources)")

    def cleanup(self):
        self.kube.run("delete", "meshes", "-l", self.selector, "--ignore-not-found", "--timeout=30s")


def snapshot(deployment, pod):
    return metrics(deployment.exec(pod, "sh", "-ec", CGROUP))


def benchmark():
    cli = parser(__doc__, "core-operator")
    cli.add_argument("--gateway", default="public-gateway-service", help="gateway for the no-op route drops")
    cli.add_argument("--virtual-service", default="public-gateway-service")
    cli.add_argument("--route-version", default="v1")
    args = cli.parse_args()
    kube = Kubernetes(args)
    deployment = Deployment(kube, args, ("args", "resources"))
    java_args = deployment.container.get("args", [])
    require(len(java_args) >= 3 and java_args[0].endswith("/java")
            and java_args[1].lstrip().startswith(("-X", "-D")),
            "Expected the Core Operator Helm container args with MEM_ARGS in the second slot")
    require(not any(entry["name"] == "CORE_OPERATOR_CONCURRENCY"
                    for entry in deployment.container.get("env", [])),
            "Remove the CORE_OPERATOR_CONCURRENCY override to match PR #243")
    installed_resources = deployment.container.get("resources", {})
    resources = {
        **installed_resources,
        "requests": {**installed_resources.get("requests", {}), "cpu": "100m", "memory": "380Mi"},
        "limits": {**installed_resources.get("limits", {}), "cpu": "1", "memory": "380Mi"},
    }
    batch = MeshBatch(kube, args, deployment.tag)
    deployment.rollout()
    emit(event="start", run=deployment.tag, context=args.context, namespace=args.namespace,
         node=args.node, resources=resources, mesh_resources=COUNT, writers=WRITERS,
         gateway=args.gateway, virtual_service=args.virtual_service, route_version=args.route_version)

    with ExitStack() as cleanup:
        cleanup.callback(deployment.restore)
        cleanup.callback(batch.cleanup)
        seed_started = time.monotonic()
        batch.apply(batch.resources(0))
        batch.complete(1, seed_started)
        for trial, variant in enumerate(("before", "after", "after", "before"), 1):
            flags = [java_args[0], FLAGS[variant], "-Xlog:gc", *java_args[2:]]
            pod, ready = deployment.start(trial, args=flags, resources=resources)
            name = pod["metadata"]["name"]
            before = snapshot(deployment, name)
            log_args = ("logs", name, "-c", args.container)
            startup_log = kube.run(*log_args)
            startup_pauses = [float(ms) for ms in GC_PAUSE.findall(startup_log)]
            require(bool(startup_pauses), "No startup GC pauses found. Check the image's JVM launcher and logs.")
            updates = batch.resources(trial)
            started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=WRITERS) as pool:
                list(pool.map(batch.apply, [updates[i::WRITERS] for i in range(WRITERS)]))
            writes = time.monotonic() - started
            durations = batch.complete(trial + 1, started)
            log = kube.run(*log_args)
            require(log.startswith(startup_log), "Container log rotated during the trial")
            burst_log = log[len(startup_log):]
            burst_pauses = [float(ms) for ms in GC_PAUSE.findall(burst_log)]
            after = snapshot(deployment, name)
            deployment.verify_running(pod)
            app_started = re.search(r"started in ([0-9.]+)s", startup_log)
            emit(trial=trial, variant=variant, node=args.node, image=deployment.image,
                 ready_s=round(ready, 2), writes_s=round(writes, 2), batch_s=round(max(durations), 2),
                 p95_s=round(sorted(durations)[math.ceil(COUNT * .95) - 1], 2),
                 median_s=round(statistics.median(durations), 2),
                 app_start_s=float(app_started[1]) if app_started else None,
                 startup_gc_count=len(startup_pauses), startup_gc_ms=round(sum(startup_pauses), 2),
                 startup_full_gc=startup_log.count("Pause Full"), burst_full_gc=burst_log.count("Pause Full"),
                 burst_gc_count=len(burst_pauses), burst_gc_ms=round(sum(burst_pauses), 2),
                 peak_mib=round(after["memory.peak"] / 2**20, 2),
                 throttled_periods=int(after.get("nr_throttled", 0) - before.get("nr_throttled", 0)),
                 oom_events=int(after["oom"]))
            require(after["oom"] == 0, "Core Operator hit the cgroup memory limit")


if __name__ == "__main__":
    sys.exit(run_cli(benchmark))
