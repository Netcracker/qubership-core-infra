#!/usr/bin/env python3
"""Maven reference consumers of a library change.

    consumers.py plan maven
    consumers.py check maven <revision> <consumer_dir> <maven_repo|skip> <out_dir> <name>

plan maven reads CONFIG and writes the Maven services to GITHUB_OUTPUT.

check writes findings.v1. A failing build is a finding and exits 0. Exit 2 means the
check could not run; the head file says why. Maven reads SETTINGS (settings.xml).
MAVEN_USERNAME and MAVEN_TOKEN belong to Maven.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from findings import finding, split_checks, write_findings


def main():
    args = sys.argv[1:]
    if len(args) < 2 or args[0] not in ("plan", "check") or args[1] != "maven":
        sys.exit(__doc__.strip())
    if args[0] == "plan":
        plan_maven()
    else:
        sys.exit(check_maven(args[2:]))


def github_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    line = f"{name}={value}\n"
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
    else:
        sys.stdout.write(line)


def plan_maven():
    config = json.loads(os.environ.get("CONFIG") or "{}")
    consumers = config.get("consumers", None)
    if consumers is False or not isinstance(consumers, dict):
        services = []
    else:
        services = (consumers.get("maven") or {}).get("services") or []
        if not isinstance(services, list):
            services = []
    github_output("consumers", json.dumps(services, separators=(",", ":")))


def check_maven(args):
    if len(args) != 5:
        print("check maven: want revision, consumer dir, maven repo, out dir, name", file=sys.stderr)
        return 2
    revision, consumer, repo, out, name = args
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    file = out / f"maven-consumers-{name.replace('/', '_')}-{revision}.json"
    tool = "maven-consumer"
    settings = os.environ.get("SETTINGS") or ""
    if not settings or not Path(settings).is_file():
        print("maven-consumer: SETTINGS is not a settings.xml", file=sys.stderr)
        return 2
    if revision != "head":
        print("maven-consumer: revision must be head", file=sys.stderr)
        return 2
    if repo in ("", "skip"):
        print(f"maven-consumer: head: skipped, {name} does not reference the installed library", file=sys.stderr)
        write_findings(file, "maven-consumers", "maven", "head", "skipped", f"{name} does not use this library build", [], [], tool)
        return 0
    if not Path(repo).is_dir():
        print(f"maven-consumer: maven repository not found: {repo}", file=sys.stderr)
        return 2
    print(f"maven-consumer: {revision}: {name}", file=sys.stderr)
    print(f"maven-consumer: {revision}: mvn verify -DskipITs", file=sys.stderr)
    proc = subprocess.run(
        ["mvn", "-B", "-ntp", "-s", settings, f"-Dmaven.repo.local={repo}", "-f", str(Path(consumer) / "pom.xml"), "verify", "-DskipITs"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode == 0:
        print(f"maven-consumer: {revision}: built", file=sys.stderr)
        write_findings(file, "maven-consumers", "maven", "head", "ok", "", split_checks("consumer-build consumer-test"), [], tool)
        return 0
    log = proc.stdout
    print(f"::group::{revision} maven log", file=sys.stderr)
    print("\n".join(log.splitlines()[-40:]), file=sys.stderr)
    print("::endgroup::", file=sys.stderr)
    if re.search(r"There are test failures|maven-surefire-plugin", log):
        print(f"maven-consumer: {revision}: tests failed", file=sys.stderr)
        detail = first_match(log, r"Tests run:|There are test failures")
        item = finding("consumer-test", f"tests fail: {detail}", package=name)
    else:
        print(f"maven-consumer: {revision}: build failed", file=sys.stderr)
        detail = first_match(log, r"ERROR|FAILURE")
        item = finding("consumer-build", f"build fails: {detail}", package=name)
    write_findings(file, "maven-consumers", "maven", "head", "ok", "", split_checks("consumer-build consumer-test"), [item], tool)
    return 0


def first_match(text, pattern):
    found = re.search(pattern, text)
    if not found:
        return ""
    line = text[found.start():].splitlines()[0]
    return line[:300]


if __name__ == "__main__":
    main()
