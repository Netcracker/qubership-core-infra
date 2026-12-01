---
name: cloud-core-lts-migration
description: Use when the user asks to move a service that depends on Qubership Cloud Core libraries (Go modules github.com/netcracker/qubership-core-lib-go*, Maven artifacts com.netcracker.cloud* and com.netcracker.core*) from one Cloud Core LTS release to another, such as "migrate my service from 26.3 to 27.1" or "update the service to release 26.4".
---

# Cloud Core LTS migration

A Cloud Core release is an LTS line such as `26.3` or `27.1`, built from the `lts/<release>` branches of the Cloud Core
repositories. There are four releases a year, `<YY>.1` to `<YY>.4`, so `27.1` follows `26.4`. This skill tells you
where the release data lives and what is not obvious about it. Plan and carry out the migration yourself. For Java,
only Maven builds are covered.

## Sources

Take release and version data only from these sources. Tags on GitHub, Maven repositories, and the `main` branches of
the libraries show versions that may belong to no release.

- **Version lists** at `https://netcracker.github.io/qubership-core-infra/lts-versions/`, rebuilt every night:
  - `go_libs_lts_<release>.txt`, one `<module path>@<tag>` per line;
  - `java_libs_lts_<release>.txt`, one `groupId:artifactId:version` per line;
  - `go_libs_main.txt` and `java_libs_main_snapshot.txt`, the newest versions on `main`, which go into the next
    release: the latest tags for Go, `-SNAPSHOT` versions for Java;
  - `errors.txt`, the data the last run failed to collect. It exists only when something failed.
- **Release notes** in [`doc/lts/<release>/`][notes] of `Netcracker/qubership-core-infra`, one page per breaking or
  large change. They start with 26.3; earlier releases have none.
- **Framework upgrade guides** in [`doc/`][doc] of the same repository, such as the Quarkus and Spring upgrades. They
  apply when the new Cloud Core versions bring a new major or minor version of the framework.

[notes]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc/lts
[doc]: https://github.com/Netcracker/qubership-core-infra/tree/main/doc

## What the sources do not make obvious

- **A release is out only when its version lists exist** for the service's language. Its `doc/lts/<release>/` folder
  appears earlier, while the release is in development. When the target release has no lists, tell the user so and
  offer to migrate to the versions from the `main` lists instead, as a preview of that release. Go on only if the user
  agrees. The `main` lists hold only the release after the newest one with lists; a later release has nothing to
  offer. The release notes of an unreleased release may still be incomplete, so say so in the report.
- **A new Go major version can be listed as `not published yet`.** The list then has no row for the old path either.
  Keep the old module at its version from the newest list that still has the old path, and report that its migration
  waits for the tag.
- **Release notes add up.** Going from 26.3 to 27.1 takes the notes of 26.4 and 27.1. Since 26.3, a release with no
  breaking changes has no folder.
- **A Go major version is part of the module path.** Match the service's modules to the list by the path without the
  `/vN` suffix.
- **Cloud Core BOMs are on the Java lists too.** Bump the BOM for the libraries whose versions it manages. Explicit
  library versions and local `dependencyManagement` overrides can keep a library on the old LTS after the BOM bump.
  Update those overrides to the target list or remove redundant ones so the BOM manages them. Verify the resolved
  Cloud Core versions against the target list.
- **A Java version on an LTS list is computed, not checked.** It is derived from the `-SNAPSHOT` version in the
  branch `pom.xml`. If it fails to resolve, report that; do not pick another version.
- **A module missing from the target list may be missing data.** Check `errors.txt` before you treat the module as
  removed.

## Where you stop

Bump the versions whose module path or Maven coordinates stay the same, then build the service. Leave alone a
dependency that is already newer than the target release.

Read every release note in the range and apply each one that concerns the service: one that names a library the
service uses, or the service itself. A note can ask for changes outside the code, such as in the Helm chart, even when
the bump alone builds.

Use the applicable release notes and framework upgrade guides for changes beyond version bumps. Without a guide,
you may still make mechanical changes whose mapping is unambiguous from the target lists and the service code,
such as updating Go `/vN` imports when the package layout and APIs stay the same. If a change requires assumptions
about undocumented behavior or an unknown replacement for a removed artifact, report it as unresolved and leave that
part unchanged. Build and run the relevant tests after the changes.

Finish with a short report: what you bumped, what you migrated and the source or evidence for each change, what you
verified, and what is left for the user. List dependencies kept above the target LTS with their current and target
versions and whether their compatibility was verified. Report the migration as partial while unresolved cases or
unverified deviations from the target LTS remain.
