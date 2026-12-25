#!/usr/bin/env python3
"""Dependency gate policy: detect what to check, apply levels and the baseline, write the report.

ci.py detect and ci.py evaluate call this. Adapters stay in library.py and consumers.py and only
write findings.v1. Schemas and defaults.json are read from this directory.
"""
import datetime
import json
import os
import re
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMAS = HERE / "schemas"
DEFAULTS = HERE / "defaults.json"
REPO_CONFIG = ".github/dependency-gate.json"
FINDINGS_SCHEMA = "dependency-gate-findings/v1"
REPORT_SCHEMA = "dependency-gate-report/v1"
MARKER = "<!-- dependency-gate -->"
CONSUMER_MARKER = "<!-- dependency-gate-consumers -->"
COMMENT_LIMIT = 20
GATE_VERSION = "dev"

OFF, INFO, WARN, FAIL = 1, 2, 3, 4
LEVEL_NAME = {OFF: "off", INFO: "info", WARN: "warn", FAIL: "fail"}
LEVEL_VALUE = {name: value for value, name in LEVEL_NAME.items()}
NEW, PREEXISTING, ALLOWED = "new", "preexisting", "allowed"
STATUS_ORDER = {NEW: 0, PREEXISTING: 1, ALLOWED: 2}
PASS, WARN_VERDICT, FAIL_VERDICT = "pass", "warn", "fail"

MAVEN, GO = "maven", "go"
CONFIG_INVALID = "config-invalid"
TOOL_ERROR = "tool-error"
SOFT_ADAPTERS = ("go-consumers", "maven-consumers")
SELECTOR_FIELDS = ("package", "version", "symbol", "vuln", "license", "path")
REGEX_LITERAL = re.compile(r"(?s)^/(.*)/([a-z]*)$")
EXCEPTION_POINTER = re.compile(r"^/exceptions/(\d+)(/|$)")
MAVEN_MANIFEST = re.compile(r"(^|/)pom\.xml$|^\.mvn/")
GO_MANIFEST = re.compile(r"(^|/)go\.(mod|sum)$")
DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# default level per ecosystem; "" is a check of the gate itself
CATALOG = {
    "apidiff-exposed": {GO: FAIL},
    "family-split": {MAVEN: OFF, GO: FAIL},
    "consumer-build": {MAVEN: FAIL, GO: FAIL},
    "consumer-test": {MAVEN: FAIL, GO: FAIL},
    "consumer-test-flaky": {GO: INFO},
    CONFIG_INVALID: {"": FAIL},
    TOOL_ERROR: {"": FAIL},
}


class GateFailure(Exception):
    """A new fail. A dry run does not raise it."""


class UsageError(Exception):
    pass


def known_check(check):
    return check in CATALOG


def is_gate_check(check):
    return "" in CATALOG.get(check, {})


def applies_to(check, ecosystem):
    levels = CATALOG.get(check, {})
    if "" in levels:
        return True
    return ecosystem in levels


def default_level(check, ecosystem, adapter):
    if check == TOOL_ERROR and adapter in SOFT_ADAPTERS:
        return WARN
    levels = CATALOG.get(check, {})
    if "" in levels:
        return levels[""]
    return levels.get(ecosystem, 0)


def match_checks(pattern):
    found = []
    for check in sorted(CATALOG):
        if not is_gate_check(check) and path_match(pattern, check):
            found.append(check)
    return found


def path_match(pattern, name):
    """Go path.Match: * is one path segment, no special **."""
    return _match(pattern, name)


def _match(pattern, name):
    i = j = 0
    while i < len(pattern):
        if pattern[i] == "*":
            i += 1
            if i == len(pattern):
                return "/" not in name[j:]
            while j <= len(name):
                if name[j:j + 1] == "/":
                    break
                if _match(pattern[i:], name[j:]):
                    return True
                j += 1
            return False
        if j >= len(name) or pattern[i] != name[j]:
            return False
        i += 1
        j += 1
    return j == len(name)


def load_schema_documents():
    docs = {}
    for name in ("config.v1.json", "findings.v1.json", "report.v1.json"):
        docs[name] = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    return docs


SCHEMAS_DOCS = load_schema_documents()


def resolve_ref(schema, root):
    while isinstance(schema, dict) and "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/"):
            raise UsageError(f"unsupported schema ref {ref}")
        node = root
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            node = node[part]
        schema = node
    return schema


def pointer(tokens):
    out = []
    for token in tokens:
        out.append("/" + token.replace("~", "~0").replace("/", "~1"))
    return "".join(out)


def schema_violations(schema, data):
    """Violations of data against a draft 2020-12 document. A non-JSON value is an error."""
    found = []
    _validate(schema, data, [], schema, found)
    return found


def _validate(schema, data, tokens, root, found):
    schema = resolve_ref(schema, root)
    if not isinstance(schema, dict):
        return
    if "allOf" in schema:
        for sub in schema["allOf"]:
            _validate(sub, data, tokens, root, found)
    if "oneOf" in schema:
        _one_of(schema["oneOf"], data, tokens, root, found)
        return
    if "anyOf" in schema:
        if not any(_matches(sub, data, root) for sub in schema["anyOf"]):
            found.append((pointer(tokens), "no alternative matches"))
        return
    if "const" in schema and data != schema["const"]:
        found.append((pointer(tokens), f"want {schema['const']!r}"))
    if "enum" in schema and data not in schema["enum"]:
        found.append((pointer(tokens), f"{data!r} is not one of {schema['enum']}"))
    if "type" in schema and not _type_ok(schema["type"], data):
        found.append((pointer(tokens), f"{_kind(data)} is not a {schema['type']}"))
        return
    if isinstance(data, str):
        if "minLength" in schema and len(data) < schema["minLength"]:
            found.append((pointer(tokens), "too short"))
        if "pattern" in schema and re.search(schema["pattern"], data) is None:
            found.append((pointer(tokens), f"does not match {schema['pattern']}"))
        if schema.get("format") == "date" and not _date_ok(data):
            found.append((pointer(tokens), "want a date yyyy-mm-dd"))
        if schema.get("format") == "uri" and not _uri_ok(data):
            found.append((pointer(tokens), "want a URI"))
    if isinstance(data, int) and not isinstance(data, bool) and "minimum" in schema and data < schema["minimum"]:
        found.append((pointer(tokens), f"below {schema['minimum']}"))
    if isinstance(data, list):
        if "minItems" in schema and len(data) < schema["minItems"]:
            found.append((pointer(tokens), "too few items"))
        if schema.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in data}) != len(data):
            found.append((pointer(tokens), "items are not unique"))
        if "items" in schema:
            for i, item in enumerate(data):
                _validate(schema["items"], item, tokens + [str(i)], root, found)
    if isinstance(data, dict):
        if "dependentRequired" in schema:
            for key, need in schema["dependentRequired"].items():
                if key in data:
                    for name in need:
                        if name not in data:
                            found.append((pointer(tokens), f"{key} requires {name}"))
        props = schema.get("properties") or {}
        additional = schema.get("additionalProperties", True)
        names = schema.get("propertyNames")
        required = schema.get("required") or []
        for name in required:
            if name not in data:
                found.append((pointer(tokens), f'missing property "{name}"'))
        for key, value in data.items():
            if names is not None:
                _validate(names, key, tokens + [key], root, found)
            if key in props:
                _validate(props[key], value, tokens + [key], root, found)
            elif additional is False:
                found.append((pointer(tokens), f'additional property "{key}" is not allowed'))
            elif isinstance(additional, dict):
                _validate(additional, value, tokens + [key], root, found)


def _matches(schema, data, root):
    found = []
    _validate(schema, data, [], root, found)
    return not found


def _one_of(options, data, tokens, root, found):
    matched = 0
    messages = []
    for sub in options:
        sub_found = []
        _validate(sub, data, tokens, root, sub_found)
        if not sub_found:
            matched += 1
        else:
            messages.extend(item[1] for item in sub_found)
    if matched != 1:
        found.append((pointer(tokens), "no alternative matches: " + "; ".join(messages)))


def _type_ok(want, data):
    if isinstance(want, list):
        return any(_type_ok(item, data) for item in want)
    if want == "object":
        return isinstance(data, dict)
    if want == "array":
        return isinstance(data, list)
    if want == "string":
        return isinstance(data, str)
    if want == "integer":
        return isinstance(data, int) and not isinstance(data, bool)
    if want == "boolean":
        return isinstance(data, bool)
    if want == "null":
        return data is None
    return True


def _kind(data):
    if data is None:
        return "null"
    if isinstance(data, bool):
        return "boolean"
    if isinstance(data, int):
        return "integer"
    if isinstance(data, str):
        return "string"
    if isinstance(data, list):
        return "array"
    if isinstance(data, dict):
        return "object"
    return type(data).__name__


def _date_ok(value):
    if DATE_TEXT.fullmatch(value) is None:
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _uri_ok(value):
    return ":" in value and not value.startswith(":")


def violation_text(items):
    parts = []
    for at, message in items:
        parts.append(f"{at}: {message}" if at else message)
    return "; ".join(parts)


def compile_matcher(value):
    if value in ("", "*"):
        return None
    found = REGEX_LITERAL.fullmatch(value)
    if found is None:
        return lambda text, expected=value: text == expected
    expr, flags = found.group(1), found.group(2)
    if flags == "i":
        expr = "(?i)" + expr
    elif flags != "":
        raise ValueError(f"unsupported regex flags {flags!r} in {value}")
    try:
        compiled = re.compile(expr)
    except re.error as exc:
        raise ValueError(f"invalid regex {value}: {exc}") from exc
    return compiled.search


def exact(value):
    return value not in ("", "*") and REGEX_LITERAL.fullmatch(value) is None


class Origin:
    def __init__(self, file, pointer="", in_repo=False):
        self.file = file
        self.pointer = pointer
        self.in_repo = in_repo

    def __str__(self):
        if not self.pointer:
            return self.file
        return self.file + "#" + self.pointer

    def locations(self):
        if not self.in_repo:
            return []
        return [{"file": self.file}]


class Rule:
    def __init__(self, matchers, checks, source, reason, until="", issue="", at=None, what=""):
        self.matchers = matchers
        self.checks = checks
        self.source = source
        self.reason = reason
        self.until = until
        self.issue = issue
        self.at = at or []
        self.what = what

    def matches(self, finding):
        if self.checks and not any(path_match(pattern, finding["check"]) for pattern in self.checks):
            return False
        values = [finding.get(field, "") or "" for field in SELECTOR_FIELDS[:-1]]
        for matcher, value in zip(self.matchers, values):
            if matcher is not None and not matcher(value):
                return False
        in_file = self.matchers[-1]
        if in_file is None:
            return True
        return any(in_file(loc.get("file", "")) for loc in finding.get("locations") or [])


def compile_selector(raw):
    matchers = []
    for field in SELECTOR_FIELDS:
        matchers.append(compile_matcher(raw.get(field, "") or ""))
    return matchers


def selector_text(raw):
    parts = []
    for field in SELECTOR_FIELDS:
        value = raw.get(field, "") or ""
        if value:
            parts.append(f"{field} {value}")
    return ", ".join(parts)


class Policy:
    def __init__(self):
        self.config = {}
        self.infra_consumers = None
        self.sources = []
        self.problems = []
        self.scope = {}
        self.ignores = {}

    def level(self, check, ecosystem, adapter, labels):
        current = default_level(check, ecosystem, adapter)
        checks = self.config.get("checks") or {}
        if checks.get(check, {}).get("level"):
            current = LEVEL_VALUE[checks[check]["level"]]
        eco = ((self.config.get("ecosystems") or {}).get(ecosystem) or {}).get("checks") or {}
        if eco.get(check, {}).get("level"):
            current = LEVEL_VALUE[eco[check]["level"]]
        by_label = 0
        levels = ((self.config.get("labels") or {}).get("levels") or {})
        for label in labels or []:
            named = (levels.get(label) or {}).get(check)
            if named:
                by_label = max(by_label, LEVEL_VALUE[named])
        if by_label:
            current = by_label
        return current

    def problem(self, check, origin, message):
        self.problems.append({
            "check": check,
            "package": str(origin),
            "message": message,
            "locations": origin.locations(),
        })

    def apply_consumers(self, on):
        if on:
            self.config["consumers"] = json.loads(self.infra_consumers)
        else:
            self.config["consumers"] = False

    def allowed_by(self, finding):
        if is_gate_check(finding["check"]):
            return None
        rules = []
        rules.extend(self.ignores.get(finding["check"], []))
        rules.extend(self.ignores.get(finding["check"] + "|" + finding.get("ecosystem", ""), []))
        for rule in rules:
            if rule.matches(finding):
                return rule
        return None


def parse_config(data, origin):
    try:
        raw = json.loads(data)
    except json.JSONDecodeError as exc:
        return None, [], exc
    violations = schema_violations(SCHEMAS_DOCS["config.v1.json"], raw)
    cfg = _config_from(raw, origin)
    errs = []
    for at, message in violations:
        found = EXCEPTION_POINTER.match(at or "")
        text = f"{at}: {message}" if at else message
        if found is not None:
            index = int(found.group(1))
            if index < len(cfg["exceptions"]):
                cfg["exceptions"][index]["_invalid"] = _join(cfg["exceptions"][index].get("_invalid", ""), text)
                continue
        errs.append(text)
    return cfg, errs, None


def _join(left, right):
    if not left:
        return right
    return left + "; " + right


def _config_from(raw, origin):
    checks = _checks(raw.get("checks"), origin, "/checks")
    ecosystems = {}
    for name, body in (raw.get("ecosystems") or {}).items():
        if not isinstance(body, dict):
            ecosystems[name] = {"checks": {}, "settings": {}}
            continue
        settings = {key: value for key, value in body.items() if key != "checks"}
        ecosystems[name] = {
            "checks": _checks(body.get("checks"), origin, f"/ecosystems/{name}/checks"),
            "settings": settings,
        }
    exceptions = []
    for index, item in enumerate(raw.get("exceptions") or []):
        if not isinstance(item, dict):
            item = {}
        item = dict(item)
        item["_origin"] = Origin(origin.file, f"/exceptions/{index}", origin.in_repo)
        exceptions.append(item)
    consumers = raw.get("consumers", None)
    return {
        "version": raw.get("version"),
        "maxExceptionDays": raw.get("maxExceptionDays") or 0,
        "locked": list(raw.get("locked") or []),
        "labels": raw.get("labels") or {},
        "ecosystems": ecosystems,
        "checks": checks,
        "families": [item for item in raw.get("families") or [] if isinstance(item, dict)],
        "consumers": consumers,
        "exceptions": exceptions,
        "_locked_present": "locked" in raw,
        "_consumers_present": "consumers" in raw,
    }


def _checks(raw, origin, at):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for check, value in raw.items():
        if isinstance(value, str):
            out[check] = {"level": value, "ignore": []}
            continue
        if not isinstance(value, dict):
            out[check] = {"level": "", "ignore": []}
            continue
        ignores = []
        for index, item in enumerate(value.get("ignore") or []):
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            entry["_origin"] = Origin(origin.file, f"{at}/{check}/ignore/{index}", origin.in_repo)
            ignores.append(entry)
        out[check] = {"level": value.get("level") or "", "ignore": ignores}
    return out


def validate_config(cfg, infra):
    errs = []
    locked = set(infra.get("locked") or [])

    def add(text):
        errs.append(text)

    def check_settings(where, ecosystem, checks):
        for check in sorted(checks):
            setting = checks[check]
            if not known_check(check):
                add(f"{where}: unknown check {check!r}")
                continue
            if ecosystem and (is_gate_check(check) or not applies_to(check, ecosystem)):
                add(f"{where}: check {check!r} cannot be set for {ecosystem}")
            elif cfg is infra and is_gate_check(check) and setting.get("level") == "off":
                add(f"{where}: check {check!r} of the gate cannot be turned off")
            if setting.get("ignore") and (is_gate_check(check) or (cfg is not infra and check in locked)):
                add(f"{where}: check {check!r} cannot have ignore rules")
            for item in setting.get("ignore") or []:
                try:
                    compile_selector(item)
                except ValueError as exc:
                    add(f"{item['_origin'].pointer}: {exc}")
            level = setting.get("level") or ""
            if cfg is infra or not level or (check not in locked and not is_gate_check(check)):
                continue
            for eco in _ecosystems_of(check, ecosystem):
                floor = _stored_level(infra, check, eco, "", [])
                if LEVEL_VALUE[level] < floor:
                    add(f"{where}: check {check!r} cannot be lower than {LEVEL_NAME[floor]}")
                    break

    for check in cfg.get("locked") or []:
        if not known_check(check):
            add(f"locked: unknown check {check!r}")
    check_settings("checks", "", cfg.get("checks") or {})
    for ecosystem in sorted(cfg.get("ecosystems") or {}):
        check_settings(
            f"ecosystems.{ecosystem}.checks",
            ecosystem,
            (cfg["ecosystems"][ecosystem].get("checks") or {}),
        )
    exclude = ((cfg.get("ecosystems") or {}).get(GO) or {}).get("settings", {}).get("exclude") or []
    if exclude is not None and not isinstance(exclude, list):
        add("ecosystems.go.exclude: want an array")
    else:
        for expr in exclude:
            try:
                re.compile(expr)
            except re.error as exc:
                add(f"ecosystems.go.exclude: {exc}")
    for label, levels in ((cfg.get("labels") or {}).get("levels") or {}).items():
        if not isinstance(levels, dict):
            continue
        for check in levels:
            if not known_check(check):
                add(f"labels.levels.{label}: unknown check {check!r}")
            elif check in locked or is_gate_check(check):
                add(f"labels.levels.{label}: check {check!r} cannot be changed by labels")
    for family in cfg.get("families") or []:
        try:
            re.compile(family.get("match", ""))
        except re.error as exc:
            add(f"families.{family.get('name', '')}: {exc}")
    if cfg.get("exceptions"):
        add("exceptions are not part of the policy")
    return errs


def _ecosystems_of(check, ecosystem):
    if ecosystem:
        return [ecosystem]
    return [name for name in (MAVEN, GO) if applies_to(check, name)]


def _stored_level(cfg, check, ecosystem, adapter, labels):
    """Level from catalog and this config, the same order Policy.level uses."""
    probe = Policy()
    probe.config = cfg
    return probe.level(check, ecosystem, adapter, labels)


def restricted(cfg):
    errs = []
    if cfg.get("maxExceptionDays"):
        errs.append("maxExceptionDays is set by the infra defaults only")
    if cfg.get("_locked_present"):
        errs.append("locked is set by the infra defaults only")
    consumers = cfg.get("consumers", None)
    if cfg.get("_consumers_present") and consumers is not False:
        errs.append("consumers is set by the infra defaults only")
    errs.sort()
    return errs


def expand_consumers(cfg, lists_file):
    consumers = cfg.get("consumers", None)
    if consumers is None or consumers is False:
        return
    if not isinstance(consumers, dict):
        raise UsageError("consumers: expected an object or false")
    groups = {
        ("go", "libs"): ((consumers.get("go") or {}).get("libs")),
        ("go", "services"): ((consumers.get("go") or {}).get("services")),
        ("maven", "services"): ((consumers.get("maven") or {}).get("services")),
    }
    needs = False
    for raw in groups.values():
        if raw is None or isinstance(raw, list):
            continue
        if not isinstance(raw, dict):
            raise UsageError("consumers: expected an object or an array")
        needs = True
    if not needs:
        return
    path = lists_file or find_lists_file()
    if not path:
        raise UsageError("consumers need .github/repos.json; pass -consumer-lists")
    repos = json.loads(Path(path).read_text(encoding="utf-8"))
    try:
        libs = _expand_group(((repos.get("go") or {}).get("libs") or []), groups[("go", "libs")], True)
        services = _expand_group(((repos.get("go") or {}).get("services") or []), groups[("go", "services")], True)
        maven = _expand_group(((repos.get("maven") or {}).get("services") or []), groups[("maven", "services")], False)
    except UsageError as exc:
        raise UsageError(str(exc)) from exc
    cfg["consumers"] = {"go": {"libs": libs, "services": services}, "maven": {"services": maven}}


def _expand_group(repos, raw, run_tests):
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, dict):
        raise UsageError("expected an object or an array")
    if not repos:
        raise UsageError("empty")
    group_tests = bool(raw.get("tests"))
    out = []
    for repo in repos:
        if not repo.get("repo"):
            raise UsageError("repository name is empty")
        out.append({
            "repo": repo["repo"],
            "module": repo.get("module") or ".",
            "tests": bool(run_tests and group_tests),
        })
    for extra in raw.get("extra") or []:
        tests = run_tests and group_tests
        if "tests" in extra:
            tests = bool(run_tests and extra["tests"])
        out.append({
            "repo": extra.get("repo", ""),
            "module": extra.get("module") or ".",
            "tests": tests,
        })
    return out


def find_lists_file():
    starts = [Path.cwd(), HERE]
    for start in starts:
        current = start.resolve()
        while True:
            candidate = current / ".github" / "repos.json"
            if candidate.is_file():
                return str(candidate)
            if current.parent == current:
                break
            current = current.parent
    return ""


def merge(infra, repo):
    out = {
        "version": infra.get("version"),
        "maxExceptionDays": infra.get("maxExceptionDays") or 0,
        "locked": list(infra.get("locked") or []),
        "labels": {"levels": _merge_maps(
            (infra.get("labels") or {}).get("levels") or {},
            (repo.get("labels") or {}).get("levels") or {},
            lambda left, right: _merge_maps(left, right, None),
        )},
        "ecosystems": _merge_maps(infra.get("ecosystems") or {}, repo.get("ecosystems") or {}, _merge_ecosystem),
        "checks": _merge_maps(infra.get("checks") or {}, repo.get("checks") or {}, _merge_check),
        "families": [dict(item) for item in infra.get("families") or []],
        "consumers": infra.get("consumers", None),
        "exceptions": [],
    }
    if not out["labels"]["levels"]:
        out["labels"] = {}
    families = out["families"]
    for item in repo.get("families") or []:
        for index, have in enumerate(families):
            if have.get("name") == item.get("name"):
                families[index] = dict(item)
                break
        else:
            families.append(dict(item))
    if repo.get("_consumers_present"):
        out["consumers"] = repo.get("consumers")
    return out


def _merge_ecosystem(left, right):
    return {
        "checks": _merge_maps(left.get("checks") or {}, right.get("checks") or {}, _merge_check),
        "settings": _merge_maps(left.get("settings") or {}, right.get("settings") or {}, None),
    }


def _merge_check(left, right):
    level = right.get("level") or left.get("level") or ""
    return {"level": level, "ignore": list(left.get("ignore") or []) + list(right.get("ignore") or [])}


def _merge_maps(base, over, combine):
    if not base and not over:
        return {}
    out = dict(base)
    for key, value in over.items():
        if key in out and combine is not None:
            value = combine(out[key], value)
        out[key] = value
    return out


def compile_ignores(cfg):
    out = {}

    def add(key, items):
        for item in items:
            out.setdefault(key, []).append(Rule(
                compile_selector(item),
                [],
                str(item["_origin"]),
                item.get("reason", ""),
            ))

    for check, setting in (cfg.get("checks") or {}).items():
        add(check, setting.get("ignore") or [])
    for ecosystem, body in (cfg.get("ecosystems") or {}).items():
        for check, setting in (body.get("checks") or {}).items():
            add(f"{check}|{ecosystem}", setting.get("ignore") or [])
    return out


def scope_of(cfg):
    scope = {}
    for ecosystem, body in (cfg.get("ecosystems") or {}).items():
        settings = body.get("settings") or {}
        item = {}
        for key, label in (("roots", "roots"), ("modules", "modules"), ("exclude", "exclude")):
            value = settings.get(key)
            if value:
                item[label] = list(value)
        if item:
            scope[ecosystem] = item
    return scope


def load(defaults, defaults_name, repo_dir, repo_rev="", today=None, lists_file=""):
    infra, errs, err = parse_config(defaults, Origin(defaults_name))
    if err is not None:
        raise UsageError(f"{defaults_name}: {err}")
    errs = list(errs) + validate_config(infra, infra)
    for item in infra["exceptions"]:
        if item.get("_invalid"):
            errs.append(item["_invalid"])
    if errs:
        raise UsageError(f"{defaults_name}: " + "; ".join(errs))
    try:
        expand_consumers(infra, lists_file)
    except UsageError as exc:
        raise UsageError(f"{defaults_name}: {exc}") from exc
    policy = Policy()
    policy.sources = [defaults_name]
    policy.infra_consumers = dumps(infra.get("consumers"))
    cfg = infra
    loaded, ok = _load_repo(policy, repo_dir, repo_rev, infra)
    if ok:
        source = REPO_CONFIG + ("@" + repo_rev if repo_rev else "")
        policy.sources.append(source)
        cfg = merge(infra, loaded)
    policy.config = cfg
    policy.ignores = compile_ignores(cfg)
    policy.scope = scope_of(cfg)
    return policy


def _load_repo(policy, repo_dir, repo_rev, infra):
    origin = Origin(REPO_CONFIG, in_repo=True)
    path = Path(repo_dir) / REPO_CONFIG
    try:
        if repo_rev:
            data = _read_at(repo_dir, repo_rev, REPO_CONFIG)
        else:
            data = path.read_bytes()
    except FileNotFoundError:
        return None, False
    except OSError as exc:
        policy.problem(CONFIG_INVALID, origin, f"cannot read: {exc}")
        return None, False
    repo, errs, err = parse_config(data, origin)
    if err is not None:
        policy.problem(CONFIG_INVALID, origin, f"not valid JSON: {err}")
        return None, False
    errs = list(errs) + validate_config(repo, infra) + restricted(repo)
    if errs:
        policy.problem(CONFIG_INVALID, origin, "the file is ignored until fixed: " + "; ".join(errs))
        return None, False
    return repo, True


def _read_at(repo_dir, rev, name):
    listed = _git(repo_dir, "ls-tree", "--name-only", rev, "--", name)
    if not listed.strip():
        raise FileNotFoundError(name)
    return _git(repo_dir, "cat-file", "blob", f"{rev}:{name}")


def _git(repo_dir, *args):
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise OSError(f"git {args[0]}: {detail}")
    return proc.stdout


def config_document(cfg):
    """config.v1 object. Empty fields stay omitted, map keys are sorted."""
    doc = {"version": cfg.get("version")}
    if cfg.get("maxExceptionDays"):
        doc["maxExceptionDays"] = cfg["maxExceptionDays"]
    if cfg.get("locked"):
        doc["locked"] = list(cfg["locked"])
    levels = (cfg.get("labels") or {}).get("levels") or {}
    if levels:
        doc["labels"] = {"levels": {label: dict(sorted(values.items())) for label, values in sorted(levels.items())}}
    ecosystems = {}
    for name in sorted(cfg.get("ecosystems") or {}):
        body = cfg["ecosystems"][name]
        item = {}
        item.update(body.get("settings") or {})
        checks = _dump_checks(body.get("checks") or {})
        if checks:
            item["checks"] = checks
        if item:
            ecosystems[name] = {key: item[key] for key in sorted(item)}
    if ecosystems:
        doc["ecosystems"] = ecosystems
    checks = _dump_checks(cfg.get("checks") or {})
    if checks:
        doc["checks"] = checks
    families = [_dump_family(item) for item in cfg.get("families") or []]
    if families:
        doc["families"] = families
    if cfg.get("_consumers_present", True) and "consumers" in cfg and cfg.get("consumers") is not None or cfg.get("consumers") is False:
        if "consumers" in cfg and (cfg.get("consumers") is False or cfg.get("consumers")):
            doc["consumers"] = _dump_consumers(cfg["consumers"])
    return doc


def _dump_checks(checks):
    out = {}
    for check in sorted(checks):
        setting = checks[check]
        item = {}
        if setting.get("level"):
            item["level"] = setting["level"]
        ignores = [_dump_ignore(entry) for entry in setting.get("ignore") or []]
        if ignores:
            item["ignore"] = ignores
        if item:
            out[check] = item
    return out


def _dump_ignore(entry):
    item = {}
    for field in SELECTOR_FIELDS:
        if entry.get(field):
            item[field] = entry[field]
    item["reason"] = entry.get("reason", "")
    return item


def _dump_family(item):
    out = {"name": item.get("name", ""), "ecosystem": item.get("ecosystem", ""), "match": item.get("match", "")}
    if item.get("key"):
        out["key"] = item["key"]
    if item.get("note"):
        out["note"] = item["note"]
    return out


def _dump_consumers(value):
    if value is False or value is None or isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return value

    def group(items):
        if not isinstance(items, list):
            return items
        dumped = []
        for entry in items:
            if not isinstance(entry, dict):
                dumped.append(entry)
                continue
            one = {"repo": entry.get("repo", ""), "module": entry.get("module") or "."}
            if entry.get("tests"):
                one["tests"] = True
            dumped.append(one)
        return dumped

    out = {}
    go = value.get("go") or {}
    maven = value.get("maven") or {}
    if "go" in value:
        out["go"] = {}
        if "libs" in go:
            out["go"]["libs"] = group(go.get("libs"))
        if "services" in go:
            out["go"]["services"] = group(go.get("services"))
    if "maven" in value:
        out["maven"] = {}
        if "services" in maven:
            out["maven"]["services"] = group(maven.get("services"))
    return out


def dumps(value, indent=None):
    raw = json.dumps(value, indent=indent, ensure_ascii=False, separators=(", ", ": ") if indent else (",", ":"))
    return raw.replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")


def finding_key(item):
    return "|".join(item.get(field, "") or "" for field in ("ecosystem", "check", "package", "version", "symbol"))


def unknown(item):
    if not item.get("ecosystem"):
        return 'finding "%s" has no ecosystem' % item.get("check", "")
    check = item.get("check", "")
    if not known_check(check) or is_gate_check(check) or not applies_to(check, item["ecosystem"]):
        return 'unknown %s check "%s"' % (item["ecosystem"], check)
    return ""


def tool_error(adapter, message):
    return {"adapter": adapter, "check": TOOL_ERROR, "package": adapter, "message": message}


def read_findings(directory):
    head, base, problems = [], [], []
    root = Path(directory)
    if not root.is_dir():
        return head, base, problems
    for path in sorted(root.rglob("*.json")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        try:
            raw = json.loads(data)
        except json.JSONDecodeError as exc:
            problems.append(tool_error(path.stem, f"{path.name}: {exc}"))
            continue
        violations = schema_violations(SCHEMAS_DOCS["findings.v1.json"], raw)
        name = ""
        if isinstance(raw, dict):
            name = ((raw.get("adapter") or {}) if isinstance(raw.get("adapter"), dict) else {}).get("name") or ""
        if violations:
            problems.append(tool_error(name or path.stem, f"{path.name}: {violation_text(violations)}"))
            continue
        if raw.get("revision") == "base":
            base.append(raw)
        else:
            head.append(raw)
    return head, base, problems


def missing(name, result):
    status, sep, reason = result.partition(": ")
    adapter = {"name": name, "status": "error", "reason": "job " + status}
    if status == "skipped":
        adapter["status"] = "skipped"
        if sep:
            adapter["reason"] = reason
        return adapter, None
    if status == "success":
        adapter["reason"] = "the job succeeded without findings"
    return adapter, tool_error(name, adapter["reason"])


def evaluate(policy, head, base, problems, expected, labels):
    adapters = []
    found = []
    seen = set()
    for document in head:
        adapter = dict(document.get("adapter") or {})
        adapters.append({key: adapter[key] for key in ("name", "ecosystem", "tool", "status", "reason") if adapter.get(key)})
        if adapter.get("status") == "error":
            found.append(tool_error(adapter.get("name", ""), adapter.get("reason") or "the adapter failed"))
        elif adapter.get("status") == "ok":
            for item in document.get("findings") or []:
                row = dict(item)
                row["ecosystem"] = row.get("ecosystem") or adapter.get("ecosystem") or ""
                row["adapter"] = adapter.get("name", "")
                problem = unknown(row)
                if problem:
                    found.append(tool_error(adapter.get("name", ""), problem))
                    continue
                found.append(row)
    for name in sorted(expected):
        if any(adapter.get("name") == name for adapter in adapters):
            continue
        adapter, problem = missing(name, expected[name])
        adapters.append({key: adapter[key] for key in ("name", "ecosystem", "tool", "status", "reason") if adapter.get(key)})
        if problem is not None:
            found.append(problem)
    baseline = set()
    for document in base:
        adapter = document.get("adapter") or {}
        if adapter.get("status") != "ok":
            print(f"no baseline: every finding counts as new ({adapter.get('name', '')})", file=sys.stderr)
            continue
        for item in document.get("findings") or []:
            row = dict(item)
            row["ecosystem"] = row.get("ecosystem") or adapter.get("ecosystem") or ""
            baseline.add(finding_key(row))
    reported = []
    for item in found:
        level = policy.level(item["check"], item.get("ecosystem", ""), item.get("adapter", ""), labels)
        rule = policy.allowed_by(item)
        if LEVEL_NAME.get(level) == "off":
            continue
        row = dict(item)
        row["level"] = LEVEL_NAME[level]
        row["key"] = finding_key(row)
        row["status"] = NEW
        if rule is not None:
            row["status"] = ALLOWED
            ref = {"source": rule.source, "reason": rule.reason}
            if rule.until:
                ref["until"] = rule.until
            if rule.issue:
                ref["issue"] = rule.issue
            row["exception"] = ref
        elif row["key"] in baseline:
            row["status"] = PREEXISTING
            if level > WARN:
                row["level"] = "warn"
        reported.append(row)
    for item in problems + policy.problems:
        row = dict(item)
        level = policy.level(row["check"], "", row.get("adapter", ""), labels)
        row["level"] = LEVEL_NAME.get(level, "fail")
        row["key"] = finding_key(row)
        row["status"] = NEW
        reported.append(row)
    reported.sort(key=lambda row: (
        -LEVEL_VALUE.get(row["level"], 0),
        STATUS_ORDER.get(row["status"], 0),
        row.get("ecosystem", ""),
        row.get("check", ""),
        row.get("package", ""),
        row.get("version", ""),
        row.get("symbol", ""),
    ))
    counts, verdict = tally(reported)
    return {
        "schema": REPORT_SCHEMA,
        "gate": "",
        "config": list(policy.sources),
        "scope": policy.scope,
        "verdict": verdict,
        "adapters": adapters,
        "findings": reported,
        "counts": counts,
    }


def tally(findings):
    counts = {"fail": 0, "warn": 0, "info": 0, "preexisting": 0, "allowed": 0}
    verdict = PASS
    for item in findings:
        status = item["status"]
        level = item["level"]
        if status == ALLOWED:
            counts["allowed"] += 1
            continue
        if status == PREEXISTING:
            counts["preexisting"] += 1
        elif status == NEW:
            if level in counts:
                counts[level] += 1
        if level == "fail":
            verdict = FAIL_VERDICT
        elif level == "warn" and verdict == PASS:
            verdict = WARN_VERDICT
    return counts, verdict


def failed(report):
    return report["verdict"] == FAIL_VERDICT and not report.get("dryRun")


def report_document(report):
    doc = {"schema": report["schema"], "gate": report.get("gate", "")}
    if report.get("repository"):
        doc["repository"] = report["repository"]
    if report.get("pullRequest"):
        doc["pullRequest"] = report["pullRequest"]
    if report.get("base"):
        doc["base"] = report["base"]
    if report.get("head"):
        doc["head"] = report["head"]
    doc["config"] = report.get("config") or []
    if report.get("scope"):
        doc["scope"] = report["scope"]
    if report.get("dryRun"):
        doc["dryRun"] = True
    doc["verdict"] = report["verdict"]
    doc["adapters"] = [_dump_adapter(item) for item in report.get("adapters") or []]
    doc["findings"] = [_dump_finding(item) for item in report.get("findings") or []]
    doc["counts"] = report["counts"]
    return doc


def _dump_adapter(item):
    out = {"name": item.get("name", ""), "status": item.get("status", "")}
    for key in ("ecosystem", "tool", "reason"):
        if item.get(key):
            out[key] = item[key]
    return out


def _dump_finding(item):
    out = {
        "key": item.get("key", ""),
        "check": item.get("check", ""),
        "level": item.get("level", ""),
        "status": item.get("status", ""),
        "message": item.get("message", ""),
    }
    if item.get("ecosystem"):
        out["ecosystem"] = item["ecosystem"]
    if item.get("adapter"):
        out["adapter"] = item["adapter"]
    for key in ("package", "version", "from", "symbol", "vuln", "license", "note"):
        if item.get(key):
            out[key] = item[key]
    locations = []
    for loc in item.get("locations") or []:
        one = {"file": loc.get("file", "")}
        if loc.get("line"):
            one["line"] = loc["line"]
        if loc.get("unit"):
            one["unit"] = loc["unit"]
        locations.append(one)
    if locations:
        out["locations"] = locations
    if item.get("exception"):
        out["exception"] = {key: value for key, value in item["exception"].items() if value}
    # schema order is not required; keep key fields even when empty strings are required
    return out


def summary(report):
    gate_rows = [item for item in report["findings"] if not item.get("ecosystem")]
    by_eco = {}
    for item in report["findings"]:
        if item.get("ecosystem"):
            by_eco.setdefault(item["ecosystem"], []).append(item)
    sections = []
    for title, rows in (("Gate", gate_rows), ("Maven", by_eco.get(MAVEN)), ("Go", by_eco.get(GO))):
        if rows:
            sections.append((title, rows))
    lines = [_head(report), "", "Adapters: " + _adapters(report.get("adapters") or [])]
    scope = report.get("scope") or {}
    if scope:
        lines.append("")
        lines.append("Scope: " + _scope(scope))
    lines.append("")
    for title, rows in sections:
        lines.append(f"#### {title}")
        lines.append("")
        lines.append(_table(rows).rstrip("\n"))
        lines.append("")
    text = "\n".join(lines)
    if text.endswith("\n\n"):
        text = text[:-1]
    return text if text.endswith("\n") else text + "\n"


def _head(report):
    lines = ["### " + _title(report)]
    if report.get("dryRun") and report.get("verdict") == FAIL_VERDICT:
        lines.append("")
        lines.append("> Warning: dry run. The check stays green.")
    counts = report["counts"]
    lines.append("")
    lines.append(
        f"{counts['fail']} fail, {counts['warn']} warn, {counts['preexisting']} already on the base branch, {counts['allowed']} allowed"
    )
    return "\n".join(lines)


def _title(report):
    if report["verdict"] == FAIL_VERDICT:
        return "❌ Dependency gate: failed"
    if report["verdict"] == WARN_VERDICT:
        return "⚠️ Dependency gate: passed with warnings"
    return "✅ Dependency gate: passed"


def _table(rows):
    lines = [
        "| | Check | Package | Version | Problem | Where |",
        "|---|---|---|---|---|---|",
    ]
    for item in rows:
        lines.append(
            "| {icon} | {check} | {package} | {version} | {problem} | {where} |".format(
                icon=_icon(item),
                check=item.get("check", ""),
                package=_code(item.get("package", "")),
                version=_code(item.get("version", "")),
                problem=_problem(item),
                where=_where(item),
            )
        )
    return "\n".join(lines) + "\n"


def _icon(item):
    if item.get("status") == ALLOWED:
        return "☑️"
    if item.get("level") == "fail":
        return "❌"
    if item.get("level") == "warn":
        return "⚠️"
    return "ℹ️"


def _problem(item):
    text = item.get("message", "")
    if item.get("from"):
        text = "from " + item["from"] + ": " + text
    if item.get("note"):
        text += " — " + item["note"]
    if item.get("status") == PREEXISTING:
        text += " (already on the base branch)"
    elif item.get("status") == ALLOWED:
        ref = item.get("exception") or {}
        text += " (allowed: " + ref.get("reason", "")
        if ref.get("until"):
            text += ", until " + ref["until"]
        text += ", " + ref.get("source", "") + ")"
    return _cell(text)


def _where(item):
    locations = item.get("locations") or []
    if not locations:
        return ""
    first = locations[0]
    text = first.get("file", "")
    if first.get("line"):
        text += f":{first['line']}"
    text = _code(text)
    extra = len(locations) - 1
    if extra > 0:
        text += f" +{extra}"
    return text


def _code(value):
    if not value:
        return ""
    return "`" + _cell(value).replace("`", "'") + "`"


def _cell(value):
    return value.replace("|", r"\|").replace("\r", "").replace("\n", "<br>")


def _scope(scope):
    parts = []
    for ecosystem in sorted(scope):
        bits = []
        item = scope[ecosystem]
        for label, key in (("only roots", "roots"), ("only modules", "modules"), ("not checked", "exclude")):
            values = item.get(key) or []
            if values:
                bits.append(label + " " + ", ".join(_code(value) for value in values))
        parts.append(ecosystem + ": " + "; ".join(bits))
    return " · ".join(parts)


def _adapters(adapters):
    if not adapters:
        return "none"
    order = []
    count = {}
    for item in adapters:
        key = (item.get("name", ""), item.get("status", ""), item.get("reason", ""))
        if key not in count:
            order.append(key)
            count[key] = 0
        count[key] += 1
    parts = []
    for name, status, reason in order:
        text = _code(name) + " "
        if count[(name, status, reason)] > 1:
            text += f"{count[(name, status, reason)]} "
        text += status
        if reason:
            text += " (" + _cell(reason) + ")"
        parts.append(text)
    return " · ".join(parts)


def comment(report, run_url):
    top = [item for item in report["findings"] if _brought(item)]
    more = 0
    if len(top) > COMMENT_LIMIT:
        more = len(top) - COMMENT_LIMIT
        top = top[:COMMENT_LIMIT]
    lines = [MARKER, _head(report)]
    if top:
        lines.append(_table(top).rstrip("\n"))
        if more:
            lines.append(f"… and {more} more.")
    if run_url:
        lines.append(f"Details: [job summary]({run_url})")
    return "\n".join(lines) + "\n"


def needs_comment(report):
    return any(_brought(item) for item in report["findings"])


def _brought(item):
    return item.get("status") == NEW and LEVEL_VALUE.get(item.get("level"), 0) >= WARN


def consumer_comment(report, details_url):
    line = consumer_line(report, details_url)
    if not line:
        return ""
    return CONSUMER_MARKER + "\n" + line + "\n"


def consumer_line(report, details_url):
    if not report or report.get("verdict") != FAIL_VERDICT:
        return ""
    line = "**Consumers:** failed"
    if report["counts"]["fail"]:
        line += f" ({report['counts']['fail']} fail)"
    line += "."
    if report.get("dryRun"):
        line += " Warning: dry run. The check stays green."
    if details_url:
        line += f" [job summary]({details_url})"
    return line


def annotate(report):
    lines = []
    for item in report["findings"]:
        if item.get("status") == ALLOWED or LEVEL_VALUE.get(item.get("level"), 0) < WARN:
            continue
        located = next((loc for loc in item.get("locations") or [] if loc.get("line")), None)
        if located is None:
            continue
        message = f"{item.get('package', '')}:{item.get('version', '')} - {item.get('message', '')}"
        if message.startswith(":"):
            message = message[1:]
        if item.get("note"):
            message += " (" + item["note"] + ")"
        message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        kind = "error" if item.get("status") == NEW and item.get("level") == "fail" else "warning"
        lines.append(
            f"::{kind} file={located['file']},line={located['line']},title=dependency-gate/{item.get('check', '')}::{message}"
        )
    return lines


def detect_roots(repo, cfg, changed):
    ecosystems = cfg.get("ecosystems") or {}
    roots = maven_roots(repo, (ecosystems.get(MAVEN) or {}).get("settings") or ecosystems.get(MAVEN) or {})
    modules = go_modules(repo, (ecosystems.get(GO) or {}).get("settings") or ecosystems.get(GO) or {})
    touches = lambda pattern: changed is None or any(pattern.search(name) for name in changed)
    return {
        "maven": bool(roots) and touches(MAVEN_MANIFEST),
        "mavenRoots": roots,
        "go": bool(modules) and touches(GO_MANIFEST),
        "goModules": modules,
    }


def maven_roots(repo, eco):
    if "roots" in eco:
        return list(eco["roots"])
    root = Path(repo)
    if (root / "pom.xml").is_file():
        return ["."]
    roots = []
    modules = set()
    if not root.is_dir():
        return []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        pom = entry / "pom.xml"
        if not entry.is_dir() or not pom.is_file():
            continue
        roots.append(entry.name)
        for name in pom_modules(pom):
            modules.add(_clean(entry.name + "/" + name.replace("\\", "/")))
    return [name for name in roots if name not in modules]


def pom_modules(path):
    try:
        project = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise UsageError(f"{path}: {exc}") from exc
    found = []
    for modules in project.findall("modules"):
        found.extend(item.text.strip() for item in modules.findall("module") if item.text and item.text.strip())
    for profile in project.findall("profiles/profile"):
        for modules in profile.findall("modules"):
            found.extend(item.text.strip() for item in modules.findall("module") if item.text and item.text.strip())
    return found


def _clean(path):
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts) if parts else "."


def go_modules(repo, eco):
    if "modules" in eco:
        return list(eco["modules"])
    skip = []
    for expr in eco.get("exclude") or []:
        skip.append(re.compile(expr))
    found = []
    root = Path(repo)
    if not root.is_dir():
        return []
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in ("vendor", "testdata") and not name.startswith(".") and not name.startswith("_")
        )
        dirnames.sort()
        if "go.mod" not in filenames:
            continue
        rel = Path(directory).resolve().relative_to(root.resolve()).as_posix()
        if rel == ".":
            rel = "."
        if any(expr.search(rel) for expr in skip):
            continue
        found.append(rel)
    return found


def changed_files(repo, base):
    proc = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", base, "HEAD"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise UsageError(f"changed files since {base}: {detail}")
    return proc.stdout.decode("utf-8", "replace").split()


def in_actions():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def pull_request():
    return os.environ.get("GITHUB_EVENT_NAME", "").startswith("pull_request")


def set_output(name, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    delim = "ghadelim_" + uuid.uuid4().hex
    while delim in value:
        delim += "x"
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{name}<<{delim}\n{value}\n{delim}\n")


def add_summary(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(text if text.endswith("\n") else text + "\n")


def github_context():
    return {
        "sha": os.environ.get("GITHUB_SHA", ""),
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "ref_name": os.environ.get("GITHUB_REF_NAME", ""),
        "run_id": os.environ.get("GITHUB_RUN_ID", ""),
        "server": os.environ.get("GITHUB_SERVER_URL", ""),
        "event_path": os.environ.get("GITHUB_EVENT_PATH", ""),
    }


def pull_request_event(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    pr = raw.get("pull_request") or {}
    base = pr.get("base") or {}
    head = pr.get("head") or {}
    labels = [item.get("name", "") for item in pr.get("labels") or [] if item.get("name")]
    return {
        "number": pr.get("number") or 0,
        "base_ref": base.get("ref") or "",
        "base_sha": base.get("sha") or "",
        "head_sha": head.get("sha") or "",
        "labels": labels,
    }


def _defaults_bytes(path):
    if path:
        return Path(path).read_bytes(), str(path).replace("\\", "/")
    return DEFAULTS.read_bytes(), "infra:defaults.json@" + GATE_VERSION


def _load_policy(repo, config_rev, defaults, today, lists):
    data, name = _defaults_bytes(defaults)
    rev = config_rev
    if not rev and pull_request():
        rev = "HEAD^1"
    day = datetime.datetime.now(datetime.timezone.utc).date()
    if today:
        day = datetime.date.fromisoformat(today)
    return load(data, name, repo, rev, day, lists)


def cmd_detect(ns):
    policy = _load_policy(ns.repo, ns.config_rev, ns.defaults, ns.today, ns.lists)
    if ns.consumers == "true":
        policy.apply_consumers(True)
    elif ns.consumers == "false":
        policy.apply_consumers(False)
    elif ns.consumers:
        raise UsageError("-consumers: true or false")
    for item in policy.problems:
        print(f"{item['check']}: {item['message']}", file=sys.stderr)
    base = ns.base
    if not base and pull_request():
        base = "HEAD^1"
    changed = None
    if base:
        changed = changed_files(ns.repo, base)
    detected = detect_roots(ns.repo, _detect_config(policy), changed)
    values = {
        "maven": dumps(detected["maven"]),
        "maven-roots": dumps(detected["mavenRoots"]),
        "go": dumps(detected["go"]),
        "go-modules": dumps(detected["goModules"]),
        "config": dumps(config_document(policy.config)),
    }
    if not in_actions():
        print(dumps(values, indent=2))
        return 0
    for key, value in values.items():
        set_output(key, value)
    return 0


def _detect_config(policy):
    """Shape detect_roots reads: ecosystem settings live next to checks."""
    ecosystems = {}
    for name, body in (policy.config.get("ecosystems") or {}).items():
        item = dict(body.get("settings") or {})
        ecosystems[name] = item
    return {"ecosystems": ecosystems}


def cmd_evaluate(ns):
    policy = _load_policy(ns.repo, ns.config_rev, ns.defaults, ns.today, ns.lists)
    expected = {}
    for item in ns.expect or []:
        name, sep, result = item.partition("=")
        if not sep:
            raise UsageError("want adapter=result")
        expected[name] = result
    labels = list(ns.label or [])
    ctx = github_context()
    number, base, head = 0, "", ctx["sha"]
    branch = ns.branch
    if pull_request():
        event = pull_request_event(ctx["event_path"])
        number, base, head = event["number"], event["base_sha"], event["head_sha"]
        branch = branch or event["base_ref"]
        labels.extend(event["labels"])
    else:
        branch = branch or ctx["ref_name"]
    files_head, files_base, problems = [], [], []
    if ns.findings and Path(ns.findings).is_dir():
        files_head, files_base, problems = read_findings(ns.findings)
    report = evaluate(policy, files_head, files_base, problems, expected, labels)
    if ns.dry_run:
        report["dryRun"] = True
    if ctx["repository"]:
        report["repository"] = ctx["repository"]
    if number:
        report["pullRequest"] = number
    if base:
        report["base"] = base
    if head:
        report["head"] = head
    report["gate"] = ns.gate or ("qubership-core-infra@" + GATE_VERSION)
    document = report_document(report)
    encoded = dumps(document, indent=2).encode("utf-8")
    violations = schema_violations(SCHEMAS_DOCS["report.v1.json"], json.loads(encoded))
    if violations:
        raise UsageError("report does not match report.v1: " + violation_text(violations))
    body = summary(report)
    run_url = ""
    if ctx["run_id"] and ctx["run_id"] != "0":
        run_url = f"{ctx['server']}/{ctx['repository']}/actions/runs/{ctx['run_id']}"
    comment_body = comment(report, run_url)
    comment_mode = ""
    if ns.comment:
        comment_mode = "post" if needs_comment(report) else "update"
    elif ns.comment_note:
        comment_body = consumer_comment(report, run_url)
        comment_mode = "post" if comment_body else "delete"
    if ns.out:
        out = Path(ns.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_bytes(encoded + b"\n")
        (out / "summary.md").write_text(body, encoding="utf-8", newline="\n")
        (out / "comment.md").write_text(comment_body, encoding="utf-8", newline="\n")
    if in_actions():
        add_summary(body)
        for line in annotate(report):
            print(line)
        set_output("verdict", report["verdict"])
        if comment_mode:
            set_output("comment", comment_mode)
    else:
        sys.stdout.write(body)
    print(
        f"dependency gate dry-run={bool(report.get('dryRun'))} verdict={report['verdict']} "
        f"fail={report['counts']['fail']} warn={report['counts']['warn']} "
        f"preexisting={report['counts']['preexisting']} allowed={report['counts']['allowed']}",
        file=sys.stderr,
    )
    if failed(report):
        raise GateFailure()
    return 0


class Flags:
    def __init__(self):
        self.repo = "."
        self.config_rev = ""
        self.defaults = ""
        self.today = ""
        self.lists = ""
        self.base = ""
        self.consumers = ""
        self.findings = ""
        self.out = ""
        self.branch = ""
        self.label = []
        self.expect = []
        self.comment = False
        self.comment_note = False
        self.dry_run = False
        self.gate = ""


def _take(args, index, flag):
    if index >= len(args) or args[index].startswith("-"):
        raise UsageError(f"{flag} needs a value")
    return args[index], index + 1


def parse_args(command, args):
    ns = Flags()
    index = 0
    while index < len(args):
        flag = args[index]
        if flag in ("-h", "--help"):
            raise SystemExit(0)
        value_flags = {
            "-repo": "repo", "-config-rev": "config_rev", "-defaults": "defaults", "-today": "today",
            "-consumer-lists": "lists", "-base": "base", "-consumers": "consumers", "-findings": "findings",
            "-out": "out", "-branch": "branch", "-gate": "gate",
        }
        if flag in value_flags:
            value, index = _take(args, index + 1, flag)
            setattr(ns, value_flags[flag], value)
            continue
        if flag == "-label":
            value, index = _take(args, index + 1, flag)
            ns.label.append(value)
            continue
        if flag == "-expect":
            value, index = _take(args, index + 1, flag)
            ns.expect.append(value)
            continue
        if flag == "-comment":
            ns.comment = True
            index += 1
            continue
        if flag == "-comment-note":
            ns.comment_note = True
            index += 1
            continue
        if flag == "-dry-run":
            ns.dry_run = True
            index += 1
            continue
        raise UsageError(f"unknown flag {flag}")
    return ns


USAGE = """usage: policy.py <command> [flags]

commands:
  evaluate  apply the policy to adapter findings and write the report
  detect    find the Maven roots and Go modules and whether their manifests changed
"""


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    command, args = argv[0], argv[1:]
    if command not in ("detect", "evaluate"):
        sys.stderr.write(USAGE)
        return 2
    try:
        ns = parse_args(command, args)
        if command == "detect":
            return cmd_detect(ns)
        return cmd_evaluate(ns)
    except SystemExit as exc:
        sys.stdout.write(USAGE)
        return int(exc.code or 0)
    except GateFailure:
        return 1
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
