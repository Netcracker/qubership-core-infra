---
migration: required
audience:
  - consumers
applies_to:
  - github.com/netcracker/qubership-core-lib-go
---

# lib-go memlimit: automemlimit v1

`github.com/netcracker/qubership-core-lib-go/v3` now depends on
`github.com/KimMachineGun/automemlimit` v1.0.2 instead of v0.7.5. The library module path stays
`/v3`. A service that only blank-imports `memlimit` keeps that import:

```go
_ "github.com/netcracker/qubership-core-lib-go/v3/memlimit"
```

The package still sets the Go memory limit at process startup to 0.9 of the cgroup memory limit.
The runtime rules for `GOMEMLIMIT` and for an unlimited cgroup change, and a service that calls
automemlimit directly has to move off the removed v0 API.

This library already requires Go 1.27.0. The upstream list of v1 changes is in the
[automemlimit v1.0.0 release notes](https://github.com/KimMachineGun/automemlimit/releases/tag/v1.0.0)
and in the [automemlimit README](https://github.com/KimMachineGun/automemlimit/blob/v1.0.2/README.md).
The library changelog is `CHANGELOG.md` in `Netcracker/qubership-core-lib-go`.

## Update the dependency

Take the `v3` release of this library that belongs to the target LTS, then run `go mod tidy`:

```bash
go get github.com/netcracker/qubership-core-lib-go/v3@<version from the LTS list>
go mod tidy
```

After `go mod tidy`, confirm that the build resolved automemlimit v1:

```bash
go list -m github.com/netcracker/qubership-core-lib-go/v3
go list -m github.com/KimMachineGun/automemlimit
```

The second command must print `v1.0.2` or a later v1. Go MVS upgrades automemlimit for every
module in the same build, including a service that never imports `memlimit` itself.

Search the service sources for a remaining v0 call, and list the packages the service imports:

```bash
go list -deps ./...
grep -R --include='*.go' -E 'SetGoMemLimit|FromCgroupV1|FromCgroupV2|AUTOMEMLIMIT_EXPERIMENT|AUTOMEMLIMIT_DEBUG'
```

`go list -deps ./...` shows whether `github.com/KimMachineGun/automemlimit/memlimit` is in the
build. `go mod why -m github.com/KimMachineGun/automemlimit` shows which module still requires it.

## Direct automemlimit callers

Replace the removed v0 functions with `memlimit.Set`. Defaults stay ratio `0.9` and provider
`FromCgroup`.

```go
// v0
limit, err := memlimit.SetGoMemLimitWithOpts()

// v1
limit, err := memlimit.Set()
```

| v0 | v1 |
| --- | --- |
| `SetGoMemLimit`, `SetGoMemLimitWithOpts`, `SetGoMemLimitWithProvider`, `SetGoMemLimitWithEnv` | `Set` |
| `FromCgroupV1`, `FromCgroupV2` | `FromCgroup` |
| `WithEnv` | removed; `Set` already reads `GOMEMLIMIT` and `AUTOMEMLIMIT` |
| `WithRefreshInterval(d)` | `WithRefreshInterval(ctx, d)` |
| `AUTOMEMLIMIT_EXPERIMENT`, `AUTOMEMLIMIT_DEBUG` | removed; use `FromSystem` when a system-memory fallback is needed |

On skip or error, v1 `Set` returns the current memory limit. v0 returned `0`. Code that treated a
zero return as "not applied" has to use the error and the skip conditions instead.

## Behavior

Check these cases even when the service compiles without source changes.

1. **A non-empty `GOMEMLIMIT`**
   - v0 and v1: automemlimit skips cgroup detection and leaves the configured limit in place.
   - `AUTOMEMLIMIT=off` still skips as well.
2. **An empty `GOMEMLIMIT=""`**
   - v0: the variable counts as set, automemlimit skips, and the previous limit stays.
   - v1: the empty value counts as unset, and automemlimit applies 0.9 of the cgroup limit.
   - Remove an empty `GOMEMLIMIT` from the deployment if the old skip was intentional. Leave a
     non-empty value in place when the process must keep a limit chosen outside automemlimit.
3. **A cgroup with no memory limit**
   - v0: `ErrNoLimit` is a skip, and the previous Go memory limit stays.
   - v1: the Go memory limit becomes `math.MaxInt64`.
4. **`AUTOMEMLIMIT_EXPERIMENT` or `AUTOMEMLIMIT_DEBUG`**
   - v0: these variables could change provider fallback or logging.
   - v1: they have no effect. Drop them from the deployment.

The `memlimit` package logs `MEMORY LIMIT set to <n> bytes (0.9 of cgroup's memory limit)` only
when it applied a finite cgroup limit. A skip, an unlimited cgroup, and a failed `Set` still log
`failed to set MEMORY LIMIT`.
