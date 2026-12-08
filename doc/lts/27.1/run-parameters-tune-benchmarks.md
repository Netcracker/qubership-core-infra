# Cloud Core benchmarks

The benchmarks compare the production JVM flags from Core Operator PR #243 and the `GOGC` defaults from Control Plane PR #502. Each comparison starts a fresh single-replica pod for four trials in baseline → tuned → tuned → baseline order. The application image stays fixed.

## What ran

- **Core Operator** compared the previous and tuned production JVM flags with a 1 CPU and 380 MiB container limit. After each pod became ready, eight parallel writers updated 100 synthetic Mesh resources with no-op route deletions through the Kubernetes API. The script measured readiness, JVM startup GC pauses, time for all resources to reconcile, and peak container memory. [bench-core-operator.py](../extra/bench-core-operator.py)

- **Control Plane** compared `GOGC=20` and `100` with a 2 CPU and 256 MiB container limit. Each trial warmed up the v3 route-read endpoint for 6 seconds with 8 clients, measured reads for 20 seconds with 16 clients, then waited for eight sequential Mesh route updates to reconcile. The default `python:3.13-alpine` load pod sends requests directly to the pod IP. [bench-control-plane.py](../extra/bench-control-plane.py)

## Run

From this directory, use Python 3 and `kubectl` against a dedicated Cloud Core test namespace with one replica and no HPA for each target deployment. The target containers need cgroup v2 metrics, including `memory.peak`. Control Plane uses the `mesh-test-routes` fixture by default. Use `--mesh` to select an existing fixture or `--create-fixture` to create one for the run.

```sh
./bench-core-operator.py --context default -n qubership-bench-dec07 --node node2 > core-operator.jsonl
./bench-control-plane.py --context default -n qubership-bench-dec07 --node node2 > control-plane.jsonl
./bench-control-plane.py --context default -n qubership-bench-dec07 --node node2 --local-client > control-plane-mac.jsonl
```

Run the commands sequentially. The scripts restart the target deployment, restore the original settings on exit, and remove temporary resources.
