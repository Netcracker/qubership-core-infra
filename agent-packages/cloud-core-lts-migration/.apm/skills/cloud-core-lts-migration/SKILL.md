---
name: cloud-core-lts-migration
description: Use when migrating a service between Qubership Cloud Core LTS releases, such as "migrate from 26.3 to 27.1". Covers Go modules github.com/netcracker/qubership-core-lib-go* and Maven artifacts com.netcracker.cloud* and com.netcracker.core*.
---

# Cloud Core LTS migration

Cloud Core LTS lines run from `<YY>.1` to `<YY>.4`, with branches named `lts/<release>`.
For Java, only Maven builds are covered.

## Sources

Take LTS membership and target versions only from these sources; library tags and Maven repositories do not establish
which LTS a version belongs to.

- **Version lists** at `https://netcracker.github.io/qubership-core-infra/lts-versions/`, rebuilt nightly:
  - `go_libs_lts_<release>.txt`, one `<module path>@<tag>` per line;
  - `java_libs_lts_<release>.txt`, one `groupId:artifactId:version` per line;
  - `go_libs_main.txt` and `java_libs_main_snapshot.txt`: latest Go tags and Java `-SNAPSHOT` versions on `main`;
  - `errors.txt`: collection failures, present only when collection lost data. Check it before treating a missing
    module as removed.
- **Release notes** in [`doc/lts/<release>/`][notes] of `Netcracker/qubership-core-infra`.
- **Framework upgrade guides** in [`doc/`][doc] of the same repository, including Quarkus and Spring upgrades.

[notes]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc/lts
[doc]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc

## What the sources do not make obvious

- **Version lists determine release availability** for the service's language; release notes can appear during
  development. Without target lists, offer `main` as a preview only for the release immediately after the newest
  one with lists. Proceed only with the user's agreement and report that preview release notes may be incomplete.
- **A new Go major version can be listed as `not published yet`.** The list then has no row for the old path either.
  Keep the old module at its version from the newest list that still has the old path, and report that its migration
  waits for the tag.
- **Match Go modules across major versions** by their paths without the `/vN` suffix.
- **Cloud Core BOMs are on the Java lists too.** Update imported Cloud Core BOMs. Explicit library versions and local
  `dependencyManagement` overrides can prevent the BOM bump from updating libraries. Align overrides with the target
  list or remove redundant ones, then verify the resolved Cloud Core versions.
- **A Java version on an LTS list is computed, not checked.** It is derived from the `-SNAPSHOT` version in the
  branch `pom.xml`. If it fails to resolve, report that; do not pick another version.

## Migration rules

Bump versions whose module path or Maven coordinates stay the same. Keep dependencies already newer than the target.

Read the notes for every release after the source through the target, and apply those concerning the service or its
libraries, including Helm changes even when the build passes. Notes start at 26.3; earlier releases have none, and
releases since 26.3 without breaking changes have no folder. Apply framework guides when the migration changes the
framework's major or minor version.

Without a guide, make only mechanical changes whose mapping is unambiguous from the target lists and service code,
such as Go `/vN` import updates with unchanged package layout and APIs. When a change requires assumptions about
undocumented behavior or an unknown artifact replacement, leave that part unchanged and report it as unresolved.
Build and run relevant tests after the changes.

Report changes with their sources or evidence, verification results, and unresolved cases. For dependencies kept
above the target LTS, list current and target versions and whether compatibility was verified. Mark the migration
as partial while unresolved cases or unverified deviations remain.
