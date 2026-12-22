---
name: cloud-core-lts-migration
description: Use when migrating a service between Qubership Cloud Core LTS releases, such as "migrate from 26.3 to 27.1". Covers Go modules github.com/netcracker/qubership-core-lib-go* and Maven artifacts com.netcracker.cloud* and com.netcracker.core*.
---

# Cloud Core LTS migration

Cloud Core LTS lines run from `<YY>.1` to `<YY>.4`, with branches named `lts/<release>`.
For example, `27.1` follows `26.4`.
For Java, only Maven builds are covered.

## Sources

Take LTS membership and target versions only from these sources. Library tags, Maven repositories, and library
`main` branches can contain versions outside the target LTS.

- **Version lists** at `https://netcracker.github.io/qubership-core-infra/lts-versions/`, rebuilt nightly:
  - `go_libs_lts_<release>.txt`, one `<module path>@<tag>` per line;
  - `java_libs_lts_<release>.txt`, one `groupId:artifactId:version` per line;
  - `go_libs_main.txt` and `java_libs_main_snapshot.txt`: latest Go tags and Java `-SNAPSHOT` versions on `main`;
  - `errors.txt`: collection failures, present only when collection lost data. Check it before treating a missing
    module as removed.
- **Release notes** in [`doc/lts/<release>/`][notes] of `Netcracker/qubership-core-infra`, one page per breaking or
  large change. Notes may open with YAML frontmatter (`migration`, `audience`, `applies_to`), whose schema is owned by
  `cloud-core-release-notes-authoring`.
- **Framework upgrade guides** in [`doc/`][doc] of the same repository, including Quarkus and Spring upgrades. The
  Spring Boot, Spring Framework, and Quarkus versions of each LTS are only on the HTML page at the version lists'
  URL, in its Frameworks rows; the version lists do not include them.

[notes]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc/lts
[doc]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc

## What the sources do not make obvious

- **Release availability.** Treat an LTS as released when its version list exists for the service's language.
  Release notes may appear before the release.
- **Unreleased targets.** If the target has no version list, tell the user it is not released. For the LTS immediately
  following the latest released LTS, offer the `main` versions as a preview. For later targets, no preview is
  available. Migrate to the preview only with the user's agreement, and report that its release notes may be
  incomplete.
- **Source release not named.** A list holds only the latest version of each library in that LTS, so compare major
  and minor versions only. For each Cloud Core dependency, take the newest LTS whose listed version is at or below the
  service's; the oldest of these is the source. If no LTS qualifies for a dependency, ask the user. Confirm the source
  with the user before making changes.
- **A new Go major version can be listed as `not published yet`.** The list then has no row for the old path either.
  Keep the service's current module path and version. Report that migration of this dependency is blocked until
  the new major is published.
- **Cloud Core BOMs are on the Java lists too.** For libraries managed by an imported Cloud Core BOM, update the BOM.
  Explicit library versions and local `dependencyManagement` overrides can prevent the BOM bump from updating
  libraries. Remove overrides that are not newer than the target list or align them with it, then verify the resolved
  Cloud Core versions.
- **Java version lists do not verify artifact publication.** If a listed version fails to resolve, report it as
  unresolved; do not substitute another version.

## Migration rules

Keep dependencies already newer than the target.

Inspect the notes for every release after the source through the target: for 26.3 to 27.1, inspect 26.4 and 27.1.
Notes start at 26.3; earlier releases have none, and releases since 26.3 without breaking changes have no folder.
When a note has YAML frontmatter, filter on it before reading the body:

- Skip `migration: none`, and skip `migration: optional` unless the user explicitly asked to adopt optional features.
- For an external service, skip notes whose `audience` includes neither `consumers` nor `api-callers`.
- When `applies_to` is present and is neither `all` nor `[all]`, skip notes whose entries match none of the service's
  resolved Cloud Core dependencies or called Cloud Core APIs. Match against resolved dependencies, transitive ones
  included (`mvn dependency:list` for Maven; `go.mod` already lists indirect modules): strip any trailing `/vN` from Go
  module paths, match Maven entries as a `groupId` or `groupId:artifactId` prefix, and match service names against
  Cloud Core APIs the service calls.

When a note has no frontmatter, a frontmatter value is outside the schema, or a match is unclear, read the body to
decide relevance. A note can apply without naming the service: check its content against the service's libraries, code,
and Helm chart. Apply every remaining note concerning the service or its libraries, including changes outside the code,
even when the build passes.

Where the service sets a Spring Boot, Spring Framework, or Quarkus version, update it to the target LTS too: the Cloud
Core BOMs do not manage these versions. Apply framework guides when the migration changes the framework's major or
minor version.

Without a guide, make only mechanical changes whose mapping is unambiguous from the target lists and service code,
such as Go `/vN` import updates with unchanged package layout and APIs. When a change requires assumptions about
undocumented behavior or an unknown artifact replacement, leave that part unchanged and report it as unresolved.
Build and run relevant tests after the changes.

Report changes with their sources or evidence, verification results, unresolved cases, and remaining actions for
the user. For dependencies kept above the target LTS, list current and target versions and whether compatibility
was verified. List every release note in the range as applied or skipped, with the reason for each skip. Mark the
migration as partial while unresolved cases or unverified deviations remain.
