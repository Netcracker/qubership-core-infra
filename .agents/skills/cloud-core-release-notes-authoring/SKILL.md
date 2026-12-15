---
name: cloud-core-release-notes-authoring
description: Use when authoring, editing, or reviewing Cloud Core LTS release notes under doc/lts/<release>/*.md. Defines the required YAML frontmatter schema and content rules so migration agents can distinguish mandatory upgrades from additive features and internal notes.
---

# Authoring Cloud Core LTS release notes

Release notes live in `doc/lts/<release>/*.md` of `Netcracker/qubership-core-infra`, one file per breaking change,
migration guide, or major release change. Both human readers and the `cloud-core-lts-migration` skill read this
directory.

## Required frontmatter

Every file under `doc/lts/<release>/*.md` opens with YAML frontmatter starting at line 1, column 0:

```yaml
---
migration: required
audience:
  - consumers
  - api-callers
applies_to:
  - github.com/netcracker/qubership-core-lib-go-fiber-server-utils
  - dbaas-agent
---
```

### Fields

- **`migration`** (required) — Whether upgrading across this release requires action from the target audience:
  - `required`: services in `audience` matching `applies_to` must change code, configuration, or deployment
    manifests, or must verify an incompatible runtime behavior change.
  - `optional`: additive feature, opt-in capability, or recommended improvement; an upgrade succeeds without adopting
    it.
  - `none`: informational note, bugfix explanation, or internal engineering record requiring no upgrade action.
- **`audience`** (required, non-empty list) — Who the note concerns:
  - `consumers`: external services built on Cloud Core Go or Java libraries, including changes to the service's own
    Helm charts and deployment manifests.
  - `api-callers`: services or clients calling Cloud Core service APIs.
  - `operators`: teams deploying or configuring Cloud Core itself (Cloud Core's own Helm charts and values, CRDs,
    cluster or operator setup).
  - `cloud-core-internal`: maintainers of Cloud Core repositories and internal build tooling.
- **`applies_to`** (list) — Required when `migration` is `required` or `optional` and `audience` includes `consumers`
  or `api-callers`; omit it otherwise.
  - Use unversioned Go module paths without `/vN` (for example,
    `github.com/netcracker/qubership-core-lib-go-dbaas-mongo-client`), Maven `groupId` or `groupId:artifactId`
    prefixes (for example, `com.netcracker.cloud.maas.client`), or Cloud Core service names (for example,
    `dbaas-agent`, `config-server`).
  - Use `all` only when every service in the named `audience` is affected.

### Classification rules

- Classify by the strictest obligation in the file. If an article combines a mandatory library migration with an
  API-caller behavior change, set `migration: required` and include both `consumers` and `api-callers` in `audience`.
- Do not mark an opt-in feature or a Cloud Core internal refactor as `migration: required`. Automated migration agents
  skip `migration: optional`, `migration: none`, and notes whose `audience` includes neither `consumers` nor
  `api-callers` when upgrading external services.
- Keep filenames descriptive of the topic, not as a substitute for frontmatter.

## Content rules for `migration: required` notes

When `migration` is `required`, make the note actionable without requiring the reader to inspect library commits:

- State prerequisites upfront (minimum Go or Java version, minimum server or driver version).
- List exact module path or artifact replacements, including subpackages (such as `/model`) and target release tags.
- Give the upgrade command sequence (`go get` and `go mod tidy`, or Maven POM/BOM update) and a verification command
  (for Go, checking the service's own imports with `go list -deps ./...` or source search and tracing any remaining
  transitive old major with `go mod why -m <module>`; for Maven, verifying resolved artifact versions).
- Show concise before/after snippets for API changes and state silent runtime behavior changes with their observable
  effect.
- Link to upstream driver or framework upgrade guides rather than copying them.
