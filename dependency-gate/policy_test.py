"""The policy the Go gate used to apply. These cases are that behavior."""
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import policy

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "internal" / "gate" / "testdata" / "findings"
REPO_FIXTURE = HERE / "internal" / "gate" / "testdata" / "repo" / policy.REPO_CONFIG
TODAY = datetime.date(2026, 10, 29)


def load(repo_config="", defaults=None, defaults_name="infra:defaults.json", repo_dir=None, repo_rev=""):
    own = repo_dir is None
    if own:
        repo_dir = tempfile.mkdtemp()
    try:
        if repo_config:
            path = Path(repo_dir) / policy.REPO_CONFIG
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(repo_config, encoding="utf-8", newline="\n")
        data = defaults if defaults is not None else policy.DEFAULTS.read_bytes()
        return policy.load(data, defaults_name, repo_dir, repo_rev, TODAY, policy.find_lists_file())
    finally:
        if own:
            shutil.rmtree(repo_dir, ignore_errors=True)


def head_file(name, eco, status, checks, *items):
    adapter = {"name": name, "status": status, "checks": checks or []}
    if eco:
        adapter["ecosystem"] = eco
    return {"schema": policy.FINDINGS_SCHEMA, "adapter": adapter, "revision": "head", "findings": list(items)}


def item(**kwargs):
    return kwargs


def matching(report, check, package):
    return [row for row in report["findings"] if row["check"] == check and package in row.get("package", "")]


def keys(report):
    return [f"{row['key']} {row['level']} {row['status']}" for row in report["findings"]]


def expect(test, report, *wants):
    for check, package, level, status in wants:
        found = matching(report, check, package)
        if status == "":
            test.assertFalse(found, keys(report))
            continue
        test.assertEqual(len(found), 1, keys(report))
        test.assertEqual(found[0]["level"], level, found[0]["key"])
        test.assertEqual(found[0]["status"], status, found[0]["key"])


def fixtures():
    head, base, problems = policy.read_findings(FIXTURES)
    if problems:
        raise AssertionError(problems)
    return head, base, problems


def git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr.decode())


def pull_request_repo(base_config, head_config):
    repo = tempfile.mkdtemp()
    git(repo, "init", "-q")
    root = Path(repo)
    (root / "pom.xml").write_text("<project/>", encoding="utf-8", newline="\n")
    config = root / policy.REPO_CONFIG
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(base_config, encoding="utf-8", newline="\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    (root / "pom.xml").write_text("<project><!-- bump --></project>", encoding="utf-8", newline="\n")
    config.write_text(head_config, encoding="utf-8", newline="\n")
    git(repo, "commit", "-q", "-am", "head")
    return repo


def event_file(base_ref, *labels):
    path = Path(tempfile.mkdtemp()) / "event.json"
    path.write_text(json.dumps({"pull_request": {
        "number": 7,
        "labels": [{"name": label} for label in labels],
        "base": {"ref": base_ref, "sha": "base-sha"},
        "head": {"ref": "renovate/x", "sha": "head-sha"},
    }}), encoding="utf-8")
    return path


def run(argv, env):
    stdout, stderr = io.StringIO(), io.StringIO()
    old = os.environ.copy()
    try:
        for key in ("GITHUB_ACTIONS", "GITHUB_EVENT_NAME", "GITHUB_EVENT_PATH", "GITHUB_SHA", "GITHUB_REF_NAME",
                    "GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_SERVER_URL", "GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY"):
            os.environ.pop(key, None)
        os.environ.update(env)
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = policy.main(argv)
    finally:
        os.environ.clear()
        os.environ.update(old)
    return code, stdout.getvalue(), stderr.getvalue()


def github_output(path):
    text = Path(path).read_text(encoding="utf-8")
    out = {}
    lines = text.split("\n")
    index = 0
    while index < len(lines):
        if "<<" not in lines[index]:
            index += 1
            continue
        name, delim = lines[index].split("<<", 1)
        index += 1
        body = []
        while index < len(lines) and lines[index] != delim:
            body.append(lines[index])
            index += 1
        out[name] = "\n".join(body)
        index += 1
    return out


class PolicyTest(unittest.TestCase):
    def test_defaults_are_valid(self):
        loaded = load()
        self.assertEqual(loaded.problems, [])
        self.assertEqual(loaded.config.get("maxExceptionDays") or 0, 0)
        self.assertEqual(loaded.config.get("locked") or [], [])

    def test_fixture_policy(self):
        report = load(REPO_FIXTURE.read_text(encoding="utf-8")).evaluate_with(fixtures())
        expect(self, report,
               ("apidiff-exposed", "openshift", "fail", "allowed"),
               ("apidiff-exposed", "opensearch-go", "fail", "new"))
        allowed = matching(report, "apidiff-exposed", "openshift")[0]
        self.assertEqual(allowed["exception"]["source"], policy.REPO_CONFIG + "#/checks/apidiff-exposed/ignore/0")
        self.assertNotIn("until", allowed["exception"])
        self.assertEqual(report["verdict"], "fail")
        self.assertTrue(policy.failed(report))
        self.assertEqual(report["counts"]["allowed"], 1)
        self.assertEqual(report["counts"]["preexisting"], 0)
        self.assertEqual(report["config"], ["infra:defaults.json", policy.REPO_CONFIG])
        self.assertEqual(report["scope"], {"go": {"modules": ["."]}})
        self.assertEqual(report["findings"][0]["level"], "fail")

    def test_baseline(self):
        old = item(check="apidiff-exposed", package="github.com/example/old", version="v1.0.0", symbol="T", message="removed")
        bumped = item(check="apidiff-exposed", package="github.com/example/new", version="v1.1.0", symbol="T", message="removed")
        base = head_file("go-library", "go", "ok", [], old)
        base["revision"] = "base"
        report = load().evaluate_with((
            [head_file("go-library", "go", "ok", ["apidiff-exposed"], old, bumped)],
            [base],
            [],
        ))
        expect(self, report,
               ("apidiff-exposed", "example/old", "warn", "preexisting"),
               ("apidiff-exposed", "example/new", "fail", "new"))
        self.assertEqual(report["counts"]["preexisting"], 1)
        self.assertEqual(
            matching(report, "apidiff-exposed", "example/old")[0]["key"],
            "go|apidiff-exposed|github.com/example/old|v1.0.0|T",
        )

    def test_verdict_fails_the_check(self):
        found = item(check="apidiff-exposed", package="g", version="v2", symbol="T", message="removed")
        report = load().evaluate_with(([head_file("go-library", "go", "ok", ["apidiff-exposed"], found)], [], []))
        self.assertEqual(report["verdict"], "fail")
        self.assertTrue(policy.failed(report))
        report["dryRun"] = True
        self.assertFalse(policy.failed(report))
        empty = load().evaluate_with(([], [], []))
        self.assertEqual(empty["verdict"], "pass")
        self.assertFalse(policy.failed(empty))

    def test_label_levels(self):
        loaded = load('{"version": 1, "checks": {"family-split": "off"}, "labels": {"levels": {"security": {"family-split": "fail"}}}}')
        row = item(check="family-split", package="github.com/example/mod", message="versions diverge")
        off = loaded.evaluate_with(([head_file("go-library", "go", "ok", ["family-split"], row)], [], []), [])
        expect(self, off, ("family-split", "example/mod", "", ""))
        raised = loaded.evaluate_with(
            ([head_file("go-library", "go", "ok", ["family-split"], row)], [], []),
            ["automerge", "security"],
        )
        expect(self, raised, ("family-split", "example/mod", "fail", "new"))

    def test_ecosystem_levels(self):
        row = item(check="consumer-build", package="p", version="1", message="does not build")
        both = [
            head_file("maven-consumers", "maven", "ok", [], row),
            head_file("go-consumers", "go", "ok", [], row),
        ]
        report = load('{"version": 1, "checks": {"consumer-build": "fail"}, "ecosystems": {"go": {"checks": {"consumer-build": "info"}}}}').evaluate_with((both, [], []))
        self.assertEqual(keys(report), ["maven|consumer-build|p|1| fail new", "go|consumer-build|p|1| info new"])
        off = load('{"version": 1, "checks": {"consumer-build": "off"}}').evaluate_with((both, [], []))
        expect(self, off, ("consumer-build", "", "", ""))

    def test_tool_errors(self):
        head = [
            head_file("osv", "maven", "error", []),
            head_file("go-library", "go", "ok", ["apidiff-exposed"], item(check="no-such-check", message="wrong check")),
            head_file("go-consumers", "go", "skipped", []),
        ]
        expected = {
            "missing": "failure", "detect": "success", "go-consumers": "success",
            "go-other": "skipped", "go-plan": "skipped: non-test build list unchanged",
        }
        for config in ("", '{"version": 1, "checks": {"tool-error": "fail"}}'):
            report = load(config).evaluate_with((head, [], []), [], expected)
            expect(self, report,
                   ("tool-error", "missing", "fail", "new"),
                   ("tool-error", "detect", "fail", "new"),
                   ("tool-error", "go-library", "fail", "new"),
                   ("tool-error", "osv", "fail", "new"),
                   ("tool-error", "go-consumers", "", ""),
                   ("tool-error", "go-other", "", ""),
                   ("tool-error", "go-plan", "", ""))
            other = next(adapter for adapter in report["adapters"] if adapter["name"] == "go-other")
            self.assertEqual(other["status"], "skipped")
            self.assertEqual(other["reason"], "job skipped")
            plan = next(adapter for adapter in report["adapters"] if adapter["name"] == "go-plan")
            self.assertEqual(plan["reason"], "non-test build list unchanged")

    def test_broken_findings_file(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        (directory / "library-head.json").write_text(
            '{"schema": "dependency-gate-findings/v1", "adapter": {"name": "library", "ecosystem": "go", "status": "ok"}, "revision": "head", "findings": []}',
            encoding="utf-8",
        )
        (directory / "sub").mkdir()
        (directory / "sub" / "broken.json").write_text('{"findings": [', encoding="utf-8")
        head, base, problems = policy.read_findings(directory)
        report = load().evaluate_with((head, base, problems))
        expect(self, report, ("tool-error", "library", "fail", "new"), ("tool-error", "broken", "fail", "new"))
        self.assertIn("checks", matching(report, "tool-error", "library")[0]["message"])

    def test_invalid_repo_config(self):
        cases = {
            "not json": '{"version": 1,',
            "schema": '{"version": 1, "mode": "strict"}',
            "unknown check": '{"version": 1, "checks": {"no-such-check": "warn"}}',
            "wrong ecosystem": '{"version": 1, "ecosystems": {"maven": {"checks": {"consumer-test-flaky": "warn"}}}}',
            "gate check off": '{"version": 1, "checks": {"exception-unused": "off"}}',
            "gate check lowered": '{"version": 1, "checks": {"tool-error": "info"}}',
            "gate check warned": '{"version": 1, "checks": {"config-invalid": "warn"}}',
            "infra only": '{"version": 1, "maxExceptionDays": 365}',
            "exceptions": '{"version": 1, "exceptions": [{"checks": ["consumer-*"], "package": "g:a", "version": "1", "reason": "r", "until": "2026-12-01"}]}',
            "unknown setting": '{"version": 1, "ecosystems": {"maven": {"plugin": "x"}}}',
            "bad regex": '{"version": 1, "ecosystems": {"go": {"exclude": ["("]}}}',
            "root with comma": '{"version": 1, "ecosystems": {"maven": {"roots": ["a,b"]}}}',
            "root outside": '{"version": 1, "ecosystems": {"maven": {"roots": ["core/../.."]}}}',
            "no roots": '{"version": 1, "ecosystems": {"maven": {"roots": []}}}',
            "module outside": '{"version": 1, "ecosystems": {"go": {"modules": [".."]}}}',
            "version 2": '{"version": 2}',
        }
        for name, config in cases.items():
            with self.subTest(name):
                loaded = load(config)
                self.assertEqual(len(loaded.problems), 1, loaded.problems)
                self.assertEqual(loaded.problems[0]["check"], "config-invalid")
                self.assertEqual(loaded.sources, ["infra:defaults.json"])
                expect(self, loaded.evaluate_with(([], [], [])), ("config-invalid", policy.REPO_CONFIG, "fail", "new"))

    def test_locked_check(self):
        infra = '{"version": 1, "locked": ["apidiff-exposed"]}'
        for config in (
            '{"version": 1, "checks": {"apidiff-exposed": "warn"}}',
            '{"version": 1, "checks": {"apidiff-exposed": {"ignore": [{"package": "g", "reason": "r"}]}}}',
            '{"version": 1, "ecosystems": {"go": {"checks": {"apidiff-exposed": "warn"}}}}',
            '{"version": 1, "labels": {"levels": {"security": {"apidiff-exposed": "warn"}}}}',
        ):
            loaded = load(config, defaults=infra.encode(), defaults_name="infra")
            self.assertEqual(len(loaded.problems), 1, loaded.problems)
            self.assertEqual(loaded.problems[0]["check"], "config-invalid")

    def test_exceptions_are_rejected(self):
        loaded = load('{"version": 1, "exceptions": [{"checks": ["consumer-*"], "package": "g:a", "version": "1", "reason": "r", "until": "2026-12-01"}]}')
        self.assertEqual(len(loaded.problems), 1)
        self.assertIn("exceptions", loaded.problems[0]["message"])
        self.assertNotIn(policy.REPO_CONFIG, loaded.sources)
        report = loaded.evaluate_with(fixtures())
        expect(self, report,
               ("apidiff-exposed", "openshift", "fail", "new"),
               ("apidiff-exposed", "opensearch-go", "fail", "new"))
        self.assertTrue(policy.failed(report))

    def test_merge(self):
        infra = """{"version": 1, "maxExceptionDays": 30,
            "labels": {"levels": {"security": {"family-split": "fail"}}},
            "ecosystems": {"go": {"checks": {"family-split": {"level": "warn", "ignore": [{"package": "a", "reason": "infra"}]}}}},
            "checks": {"consumer-test-flaky": "warn"},
            "families": [{"name": "bun", "ecosystem": "go", "match": "^bun"}, {"name": "otel", "ecosystem": "go", "match": "^otel"}],
            "consumers": {"go": {"services": [{"repo": "a/b", "module": "m"}]}}}"""
        repo = """{"version": 1,
            "labels": {"levels": {"security": {"apidiff-exposed": "fail"}}},
            "ecosystems": {"maven": {"roots": ["."]}, "go": {"checks": {"family-split": {"level": "fail", "ignore": [{"package": "b", "reason": "repo"}]}}}},
            "checks": {"consumer-test-flaky": "info"},
            "families": [{"name": "otel", "ecosystem": "go", "match": "^go.opentelemetry.io/otel", "key": "stable"}],
            "consumers": false}"""
        loaded = load(repo, defaults=infra.encode(), defaults_name="infra")
        self.assertEqual(loaded.problems, [])
        cfg = loaded.config
        self.assertEqual(cfg["maxExceptionDays"], 30)
        self.assertEqual(cfg["labels"]["levels"]["security"], {"family-split": "fail", "apidiff-exposed": "fail"})
        down = cfg["ecosystems"]["go"]["checks"]["family-split"]
        self.assertEqual(down["level"], "fail")
        self.assertEqual(len(down["ignore"]), 2)
        self.assertEqual(cfg["ecosystems"]["maven"]["settings"]["roots"], ["."])
        self.assertEqual(cfg["checks"]["consumer-test-flaky"]["level"], "info")
        self.assertEqual(cfg["families"][1]["match"], "^go.opentelemetry.io/otel")
        self.assertEqual(cfg["families"][1]["key"], "stable")
        self.assertIs(cfg["consumers"], False)
        document = policy.config_document(cfg)
        violations = policy.schema_violations(policy.SCHEMAS_DOCS["config.v1.json"], document)
        self.assertEqual(violations, [], document)
        report = loaded.evaluate_with(([head_file(
            "go-library", "go", "ok", ["family-split"],
            item(check="family-split", package="a", message="m"),
            item(check="family-split", package="b", message="m"),
            item(check="family-split", package="y", message="m"),
        )], [], []))
        expect(self, report,
               ("family-split", "a", "fail", "allowed"),
               ("family-split", "b", "fail", "allowed"),
               ("family-split", "y", "fail", "new"))
        self.assertEqual(
            matching(report, "family-split", "a")[0]["exception"]["source"],
            "infra#/ecosystems/go/checks/family-split/ignore/0",
        )

    def test_report_matches_schema(self):
        full = load(REPO_FIXTURE.read_text(encoding="utf-8")).evaluate_with(fixtures())
        full["repository"] = "Netcracker/qubership-core-java-libs"
        full["pullRequest"] = 230
        full["gate"] = "qubership-core-infra@test"
        dry = load().evaluate_with(([], [], []))
        dry["dryRun"] = True
        empty = load().evaluate_with(([], [], []))
        for report in (full, dry, empty):
            document = policy.report_document(report)
            violations = policy.schema_violations(policy.SCHEMAS_DOCS["report.v1.json"], document)
            self.assertEqual(violations, [], document)

    def test_adapter_of_several_ecosystems(self):
        osv = head_file(
            "osv", "", "ok", ["family-split"],
            item(ecosystem="maven", check="family-split", package="org.yaml:snakeyaml", version="2.4", message="versions diverge"),
            item(ecosystem="go", check="family-split", package="golang.org/x/net", version="v0.40.0", message="versions diverge"),
            item(check="family-split", package="left-pad", message="no ecosystem"),
            item(ecosystem="go", check="no-such-check", package="x", message="unknown"),
        )
        base = head_file("osv", "", "ok", [], item(ecosystem="go", check="family-split", package="golang.org/x/net", version="v0.40.0", message="old"))
        base["revision"] = "base"
        report = load('{"version": 1, "ecosystems": {"go": {"checks": {"family-split": "fail"}}}}').evaluate_with(([osv], [base], []))
        expect(self, report, ("family-split", "snakeyaml", "", ""), ("family-split", "x/net", "warn", "preexisting"))
        net = matching(report, "family-split", "x/net")[0]
        self.assertEqual(net["ecosystem"], "go")
        self.assertEqual(net["key"], "go|family-split|golang.org/x/net|v0.40.0|")
        messages = [f"{row['level']} {row['status']} {row['message']}" for row in matching(report, "tool-error", "")]
        self.assertEqual(messages, [
            'fail new finding "family-split" has no ecosystem',
            'fail new unknown go check "no-such-check"',
        ])

    def test_infra_exceptions_are_rejected(self):
        infra = policy.DEFAULTS.read_text(encoding="utf-8").replace(
            '"version": 1,',
            '"version": 1, "exceptions": [{"checks": ["consumer-*"], "package": "g:a", "version": "1", "reason": "infra", "until": "2026-12-01"}],',
            1,
        )
        with self.assertRaises(policy.UsageError) as caught:
            policy.load(infra.encode(), "infra", tempfile.mkdtemp(), "", TODAY, policy.find_lists_file())
        self.assertIn("exceptions", str(caught.exception))

    def test_repo_config_at_revision(self):
        repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        git(repo, "init", "-q")
        Path(repo, "README.md").write_text("x", encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "no config")
        config = Path(repo) / policy.REPO_CONFIG
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"version": 1, "checks": {"family-split": "warn"}}', encoding="utf-8")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "warn")
        config.write_text('{"version": 1, "checks": {"family-split": "off"}}', encoding="utf-8")
        git(repo, "commit", "-q", "-am", "relax")
        base = load(repo_dir=repo, repo_rev="HEAD^1")
        self.assertEqual(base.config["checks"]["family-split"]["level"], "warn")
        self.assertEqual(base.sources, ["infra:defaults.json", policy.REPO_CONFIG + "@HEAD^1"])
        unknown = load(repo_dir=repo, repo_rev="HEAD~5")
        self.assertNotIn("family-split", unknown.config.get("checks") or {})
        self.assertEqual(len(unknown.problems), 1)
        self.assertEqual(unknown.problems[0]["check"], "config-invalid")

    def test_apply_consumers(self):
        loaded = load('{"version": 1, "consumers": false}')
        self.assertIs(loaded.config["consumers"], False)
        loaded.apply_consumers(True)
        self.assertNotEqual(loaded.config["consumers"], False)
        self.assertIn("qubership", json.dumps(loaded.config["consumers"]))
        loaded.apply_consumers(False)
        self.assertIs(loaded.config["consumers"], False)

    def test_consumer_lists(self):
        consumers = load().config["consumers"]
        libs, services, maven = consumers["go"]["libs"], consumers["go"]["services"], consumers["maven"]["services"]
        self.assertEqual(len(libs), 20)
        self.assertEqual(len(services), 7)
        self.assertEqual(len(maven), 2)
        for entry in libs + services:
            self.assertTrue(entry["tests"], entry["repo"])
        for entry in maven:
            self.assertFalse(entry["tests"])
            self.assertEqual(entry["module"], ".")
        got = {entry["repo"]: entry["module"] for entry in libs + services}
        self.assertEqual(got["Netcracker/qubership-core-site-management"], "site-management-service")
        self.assertEqual(got["Netcracker/qubership-core-control-plane"], "control-plane")
        self.assertEqual(got["Netcracker/qubership-mini-core"], "core-legacy-api/core-legacy-api-service")
        self.assertEqual(got["Netcracker/qubership-core-lib-go"], ".")
        self.assertNotIn("Netcracker/qubership-rate-limiter", got)
        self.assertNotIn("Netcracker/qubership-core-test-apps", got)
        names = {entry["repo"] for entry in maven}
        self.assertIn("Netcracker/qubership-core-config-server", names)
        self.assertIn("Netcracker/qubership-core-core-operator", names)

    def test_detect_ecosystems(self):
        top = {
            "parent/pom.xml": '<project><modules><module>../bom</module></modules><profiles><profile><modules><module>../extra</module></modules></profile></profiles></project>',
            "bom/pom.xml": "<project/>",
            "extra/pom.xml": "<project/>",
            "tools/pom.xml": "<project/>",
            "docs/readme.md": "",
            "service/go.mod": "module example.com/service",
            "service/go.sum": "",
            "vendor/x/go.mod": "module x",
            "a/testdata/go.mod": "module td",
            ".git/go.mod": "module hidden",
            "go.mod": "module example.com/root",
        }
        configured = {"pom.xml": "<project/>", "go.mod": "module m", "test-apps/a/go.mod": "module a"}
        cases = [
            ("root pom", {"pom.xml": "<project/>", "lib/pom.xml": "<project/>"}, {}, ["README.md"],
             {"maven": False, "mavenRoots": ["."], "go": False, "goModules": []}),
            ("top-level poms, go.sum changed", top, {}, ["service/go.sum", "tools/src/Main.java"],
             {"maven": False, "mavenRoots": ["parent", "tools"], "go": True, "goModules": [".", "service"]}),
            ("top-level poms, everything", top, {}, None,
             {"maven": True, "mavenRoots": ["parent", "tools"], "go": True, "goModules": [".", "service"]}),
            ("top-level poms, maven config changed", top, {}, [".mvn/maven.config"],
             {"maven": True, "mavenRoots": ["parent", "tools"], "go": False, "goModules": [".", "service"]}),
            ("configured roots and excludes", configured,
             {"maven": {"roots": ["core"]}, "go": {"exclude": ["^test-apps/"]}}, None,
             {"maven": True, "mavenRoots": ["core"], "go": True, "goModules": ["."]}),
            ("configured modules", configured, {"go": {"modules": ["test-apps/a"]}}, None,
             {"maven": True, "mavenRoots": ["."], "go": True, "goModules": ["test-apps/a"]}),
        ]
        for name, files, ecosystems, changed, want in cases:
            with self.subTest(name):
                directory = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, directory, True)
                for rel, content in files.items():
                    path = directory / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content, encoding="utf-8", newline="\n")
                got = policy.detect_roots(directory, {"ecosystems": ecosystems}, changed)
                self.assertEqual(got, want)


def _attach_evaluate():
    def evaluate_with(self, found, labels=None, expected=None):
        head, base, problems = found
        return policy.evaluate(self, head, base, problems, expected or {}, labels or [])

    policy.Policy.evaluate_with = evaluate_with


_attach_evaluate()


class RenderTest(unittest.TestCase):
    def report(self):
        return {
            "verdict": "fail",
            "adapters": [
                {"name": "maven-consumers", "status": "ok"},
                {"name": "go-library", "status": "skipped", "reason": "go.mod unchanged"},
            ],
            "findings": [
                {"level": "fail", "status": "new", "ecosystem": "maven", "check": "consumer-build",
                 "package": "Netcracker/qubership-core-config-server", "version": "1", "message": "does not build",
                 "note": "a|b", "locations": [{"file": "pom.xml", "line": 10}, {"file": "lib/pom.xml"}]},
                {"level": "warn", "status": "preexisting", "ecosystem": "go", "check": "family-split",
                 "package": "github.com/uptrace/bun", "version": "v1.2.0", "message": "versions diverge",
                 "locations": [{"file": "go.mod", "line": 7}]},
                {"level": "fail", "status": "allowed", "ecosystem": "go", "check": "apidiff-exposed",
                 "package": "github.com/opensearch-project/opensearch-go/v4", "message": "incompatible",
                 "locations": [{"file": "go.mod", "line": 7}],
                 "exception": {"source": ".github/dependency-gate.json#/exceptions/5", "reason": "coordinated", "until": "2026-11-05"}},
                {"level": "warn", "status": "new", "check": "exception-unused",
                 "package": ".github/dependency-gate.json#/exceptions/1", "message": "matches nothing"},
            ],
            "counts": {"fail": 1, "warn": 1, "info": 1, "preexisting": 1, "allowed": 1},
        }

    def test_summary(self):
        report = self.report()
        text = policy.summary(report)
        self.assertTrue(text.startswith("### ❌ Dependency gate: failed\n"), text)
        for want in (
            "1 fail, 1 warn, 1 already on the base branch, 1 allowed",
            "`maven-consumers` ok · `go-library` skipped (go.mod unchanged)",
            "| ❌ | consumer-build | `Netcracker/qubership-core-config-server` | `1` | does not build — a\\|b | `pom.xml:10` +1 |",
            "versions diverge (already on the base branch)",
            "| ☑️ | apidiff-exposed |",
            "(allowed: coordinated, until 2026-11-05, .github/dependency-gate.json#/exceptions/5)",
            "#### Gate\n", "#### Maven\n", "#### Go\n",
        ):
            self.assertIn(want, text)
        report["dryRun"] = True
        self.assertIn("> Warning: dry run. The check stays green.", policy.summary(report))
        report["verdict"] = "pass"
        report["findings"] = []
        self.assertTrue(policy.summary(report).startswith("### ✅ Dependency gate: passed\n"))

    def test_summary_matrix_and_scope(self):
        report = self.report()
        report["adapters"] = [{"name": "go-consumers", "status": "ok"}] * 28
        report["adapters"].append({"name": "go-consumers", "status": "error", "reason": "a/b: the job failed"})
        report["adapters"].append({"name": "maven-consumers", "status": "skipped", "reason": "job skipped"})
        self.assertIn(
            "`go-consumers` 28 ok · `go-consumers` error (a/b: the job failed) · `maven-consumers` skipped (job skipped)",
            policy.summary(report),
        )
        report["scope"] = {
            "maven": {"roots": ["core"]},
            "go": {"modules": [".", "tools"], "exclude": ["^a/", "^b|c/"]},
        }
        self.assertIn(
            "\n\nScope: go: only modules `.`, `tools`; not checked `^a/`, `^b\\|c/` · maven: only roots `core`\n",
            policy.summary(report),
        )

    def test_comment(self):
        report = self.report()
        for index in range(25):
            report["findings"].append({
                "level": "warn", "status": "new", "ecosystem": "go", "check": "family-split",
                "package": f"m{index}", "message": "untidy",
            })
        text = policy.comment(report, "https://github.com/o/r/actions/runs/1")
        self.assertIn(policy.MARKER + "\n### ❌ Dependency gate: failed", text)
        self.assertIn("… and 7 more.", text)
        self.assertIn("[job summary](https://github.com/o/r/actions/runs/1)", text)
        self.assertEqual(text.count("\n| ❌ |") + text.count("\n| ⚠️ |"), policy.COMMENT_LIMIT)
        self.assertNotIn("apidiff-exposed", text)

    def test_consumer_line(self):
        report = self.report()
        report["counts"]["fail"] = 12
        url = "https://github.com/o/r/actions/runs/1/job/2"
        self.assertEqual(policy.consumer_line(report, url), f"**Consumers:** failed (12 fail). [job summary]({url})")
        report["dryRun"] = True
        self.assertEqual(
            policy.consumer_line(report, ""),
            "**Consumers:** failed (12 fail). Warning: dry run. The check stays green.",
        )
        report["dryRun"] = False
        self.assertEqual(policy.consumer_comment(report, url), policy.CONSUMER_MARKER + "\n" + policy.consumer_line(report, url) + "\n")
        report["verdict"] = "pass"
        self.assertEqual(policy.consumer_line(report, url), "")
        self.assertEqual(policy.consumer_comment(report, url), "")

    def test_annotations(self):
        lines = policy.annotate(self.report())
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("::error file=pom.xml,line=10,title=dependency-gate/consumer-build::Netcracker/qubership-core-config-server:1 - does not build"))
        self.assertTrue(lines[1].startswith("::warning file=go.mod,line=7,"))


class CommandTest(unittest.TestCase):
    def test_evaluate_local(self):
        out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, out, True)
        code, stdout, _ = run(["evaluate", "-repo", tempfile.mkdtemp(), "-findings", str(FIXTURES), "-out", out, "-today", "2026-10-29", "-branch", "feature/x", "-expect", "go-library=success"], {})
        self.assertEqual(code, 1)
        report = json.loads((Path(out) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["verdict"], "fail")
        self.assertNotIn("dryRun", report)
        self.assertTrue(stdout.startswith("### "))
        self.assertNotIn("::", stdout)
        self.assertNotIn("dry run", stdout)
        code, _, _ = run(["evaluate", "-repo", tempfile.mkdtemp(), "-findings", str(FIXTURES), "-out", out, "-today", "2026-10-29", "-dry-run"], {})
        self.assertEqual(code, 0)
        summary = (Path(out) / "summary.md").read_text(encoding="utf-8")
        self.assertIn("❌ Dependency gate: failed", summary)
        self.assertIn("> Warning: dry run. The check stays green.", summary)
        report = json.loads((Path(out) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["verdict"], "fail")
        self.assertTrue(report["dryRun"])

    def test_evaluate_pull_request(self):
        repo = pull_request_repo('{"version": 1}', '{"version": 1, "checks": {"apidiff-exposed": "off"}}')
        self.addCleanup(shutil.rmtree, repo, True)
        work = Path(tempfile.mkdtemp())
        out = tempfile.mkdtemp()
        env = {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": "merge-sha",
            "GITHUB_EVENT_PATH": str(event_file("feature/x")),
            "GITHUB_OUTPUT": str(work / "output"), "GITHUB_STEP_SUMMARY": str(work / "summary"),
        }
        code, stdout, _ = run(["evaluate", "-repo", repo, "-findings", str(FIXTURES), "-out", out, "-today", "2026-10-29", "-comment", "-gate", "qubership-core-infra@test"], env)
        self.assertEqual(code, 1, stdout)
        report = json.loads((Path(out) / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["pullRequest"], 7)
        self.assertEqual(report["base"], "base-sha")
        self.assertEqual(report["head"], "head-sha")
        self.assertEqual(report["gate"], "qubership-core-infra@test")
        self.assertEqual(report["config"], ["infra:defaults.json@dev", policy.REPO_CONFIG + "@HEAD^1"])
        self.assertIn("::error file=", stdout)
        output = github_output(work / "output")
        self.assertEqual(output["verdict"], "fail")
        self.assertEqual(output["comment"], "post")
        self.assertTrue((work / "summary").read_text(encoding="utf-8").startswith("### ❌ Dependency gate: failed"))
        self.assertIn(policy.MARKER, (Path(out) / "comment.md").read_text(encoding="utf-8"))

    def test_evaluate_comment_note(self):
        repo = pull_request_repo('{"version": 1}', '{"version": 1}')
        self.addCleanup(shutil.rmtree, repo, True)
        work = Path(tempfile.mkdtemp())
        out = tempfile.mkdtemp()
        env = {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "pull_request", "GITHUB_REPOSITORY": "o/r",
            "GITHUB_EVENT_PATH": str(event_file("main")), "GITHUB_RUN_ID": "9", "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_OUTPUT": str(work / "output"), "GITHUB_STEP_SUMMARY": str(work / "summary"),
        }
        code, _, _ = run(["evaluate", "-repo", repo, "-findings", str(FIXTURES), "-out", out, "-today", "2026-10-29", "-comment-note"], env)
        self.assertEqual(code, 1)
        self.assertEqual(github_output(work / "output")["comment"], "post")
        text = (Path(out) / "comment.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(policy.CONSUMER_MARKER + "\n**Consumers:** failed"))
        self.assertIn("https://github.com/o/r/actions/runs/9", text)
        self.assertNotIn("apidiff-exposed", text)
        code, _, _ = run(["evaluate", "-repo", repo, "-out", out, "-today", "2026-10-29", "-comment-note"], env)
        self.assertEqual(code, 0)
        self.assertEqual(github_output(work / "output")["comment"], "delete")
        self.assertEqual((Path(out) / "comment.md").read_text(encoding="utf-8"), "")

    def test_detect_and_consumers_flag(self):
        repo = pull_request_repo(
            '{"version": 1, "ecosystems": {"maven": {"roots": ["base"]}}}',
            '{"version": 1, "ecosystems": {"maven": {"roots": ["head"]}}}',
        )
        self.addCleanup(shutil.rmtree, repo, True)
        code, stdout, err = run(["detect", "-repo", repo], {"GITHUB_EVENT_NAME": "pull_request"})
        self.assertEqual(code, 0, err)
        got = json.loads(stdout)
        self.assertEqual(got["maven"], "true")
        self.assertEqual(got["maven-roots"], '["base"]')
        self.assertEqual(got["go"], "false")
        self.assertIn('"base"', got["config"])
        code, stdout, err = run(["detect", "-repo", repo], {"GITHUB_EVENT_NAME": "push"})
        self.assertEqual(code, 0, err)
        got = json.loads(stdout)
        self.assertEqual(got["maven"], "true")
        self.assertIn('"head"', got["config"])
        code, stdout, err = run(["detect", "-repo", tempfile.mkdtemp(), "-consumers", "false"], {})
        self.assertEqual(code, 0, err)
        self.assertIn('"consumers":false', json.loads(stdout)["config"])


class FindingsScriptTest(unittest.TestCase):
    def test_write_findings_matches_schema(self):
        import findings
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        out = directory / "go-library-head.json"
        emitted = findings.finding_from_args(
            "apidiff-exposed", "incompatible change",
            ["package=example.com/m", "version=v1.2.0", "from=v1.1.0", "symbol=T", "vuln=GO-2026-0001",
             "note=x.go:1: undefined\ny.go:2: undefined", "loc=go.mod:7", "loc=sub/x.go"],
            "m",
        )
        findings.write_findings(out, "go-library", "go", "head", "ok", "", findings.split_checks("apidiff-exposed family-split apidiff-exposed"), [emitted], "go-dep-check")
        head, _, problems = policy.read_findings(directory)
        self.assertEqual(problems, [])
        self.assertEqual(head[0]["adapter"]["checks"], ["apidiff-exposed", "family-split"])
        self.assertEqual(head[0]["findings"][0]["locations"][0], {"file": "go.mod", "line": 7, "unit": "m"})
        empty = findings.finding_from_args("family-split", "versions diverge", ["package=", "loc="], "")
        raw = json.dumps(empty)
        self.assertNotIn("package", raw)
        self.assertNotIn("locations", raw)

    def test_new_vet(self):
        import findings
        unused = "a.go:7:2: result of fmt.Sprintf call not used"
        cases = [
            ("moved", "# m\n" + unused + "\n", "# m\na.go:12:2: result of fmt.Sprintf call not used\n", []),
            ("added", unused + "\n", "a.go:12:2: result of fmt.Sprintf call not used\na.go:15: printf: wrong verb\n", ["a.go:15: printf: wrong verb"]),
            ("twice", unused + "\n", "a.go:3:2: result of fmt.Sprintf call not used\n" + unused + "\n", ["a.go:3:2: result of fmt.Sprintf call not used"]),
            ("other file", unused + "\n", "b.go:7:2: result of fmt.Sprintf call not used\n", ["b.go:7:2: result of fmt.Sprintf call not used"]),
            ("no base", "", "go: downloading x v1\n" + unused + "\n", [unused]),
        ]
        for name, old, new, want in cases:
            with self.subTest(name):
                self.assertEqual(findings.new_vet(old, new), want)


if __name__ == "__main__":
    unittest.main()
