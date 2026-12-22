#!/usr/bin/env python3
"""
Generate HTML report with LTS and main versions for Java and Go repositories.

    lts-versions.py [output.html]
      --java-libs-repos <file>      text file with Netcracker/repo lines (Java libs)
      --java-services-repos <file>  text file with Netcracker/repo lines (Java services)
      --go-libs-repos <file>        text file with Netcracker/repo lines (Go libs)
      --go-services-repos <file>    text file with Netcracker/repo lines (Go services)
"""
import argparse
import concurrent.futures
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

_SCRIPT_DIR = Path(__file__).resolve().parent

NOT_PUBLISHED = 'not published yet'

ERRORS_FILE = 'errors.txt'

SPRING_BOOT = 'Spring Boot'
SPRING_FRAMEWORK = 'Spring Framework'
QUARKUS = 'Quarkus'
FRAMEWORKS = (SPRING_BOOT, SPRING_FRAMEWORK, QUARKUS)

_FRAMEWORK_GROUPS = {
    'org.springframework.boot': SPRING_BOOT,
    'org.springframework': SPRING_FRAMEWORK,
    'io.quarkus': QUARKUS,
    'io.quarkus.platform': QUARKUS,
}

_PROPERTY_REF = re.compile(r'\$\{([^}]+)\}')

SPRING_BOOT_BOM_URL = ('https://repo1.maven.org/maven2/org/springframework/boot/spring-boot-dependencies/'
                       '{0}/spring-boot-dependencies-{0}.pom')
SPRING_BOOT_BOM_ATTEMPTS = 3
SPRING_BOOT_BOM_RETRY_DELAY = 5

_NON_RUNTIME_DIRS = frozenset({
    '.github', '.gitlab', '.circleci', '.vscode', '.idea', '.qubership', 'docs', 'doc',
})
_NON_RUNTIME_EXTENSIONS = ('.md', '.mdx', '.rst', '.adoc')
_NON_RUNTIME_FILES = frozenset({
    '.gitignore', '.gitattributes', '.editorconfig', '.dockerignore',
    '.travis.yml', 'jenkinsfile', 'renovate.json', 'renovate.json5',
    '.renovaterc', '.renovaterc.json', 'codeowners', 'license', 'notice',
    'sonar-project.properties', 'codecov.yml', '.codecov.yml',
})
_NON_RUNTIME_PREFIXES = (
    'license.', 'notice.', '.markdownlint', '.yamllint',
    '.pre-commit-config', '.golangci', '.checkstyle', '.sonar',
)
_RELEASE_BOOKKEEPING_PREFIXES = (
    '[maven-release-plugin] prepare for next development iteration',
    '[maven-release-plugin] prepare release ',
    'switch inter-module deps to SNAPSHOT after release',
)
_SEMVER_TAG_RE = re.compile(r'^v?\d+\.\d+')
_SHA_RE = re.compile(r'^[0-9a-f]{40}$')
_MAX_UNRELEASED_TOOLTIP_COMMITS = 20

_errors = []


def record_error(tab, message):
    _errors.append(f'{tab}: {message}')


# ── Git helpers ───────────────────────────────────────────────────────────────

def git_text(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True, text=True, check=True,
    ).stdout


def git_bytes(repo, *args):
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        capture_output=True, check=True,
    ).stdout


@lru_cache(maxsize=None)
def ref_exists(repo, ref):
    try:
        git_text(repo, 'rev-parse', '--verify', ref)
        return True
    except subprocess.CalledProcessError:
        return False


def _clone_repo(org_repo, token, tmpdir):
    name = org_repo.split('/')[-1]
    dest = Path(tmpdir) / name
    url  = f'https://x-token-auth:{token}@github.com/{org_repo}.git'
    subprocess.run(
        ['git', 'clone', '--filter=blob:none', '--no-checkout', url, str(dest)],
        capture_output=True, check=True,
    )
    return dest


def read_repos_file(path):
    return [
        line.strip() for line in Path(path).read_text(encoding='utf-8').splitlines()
        if line.strip() and not line.strip().startswith('#')
    ]


def is_non_runtime_path(path):
    """Return True when path is CI, documentation, or repository metadata."""
    clean = path.removeprefix('./')
    parts = clean.split('/')
    if any(part.lower() in _NON_RUNTIME_DIRS for part in parts[:-1]):
        return True
    name = parts[-1].lower()
    if name in _NON_RUNTIME_FILES:
        return True
    if name.endswith(_NON_RUNTIME_EXTENSIONS):
        return True
    return name.startswith(_NON_RUNTIME_PREFIXES)


def is_release_bookkeeping(subject):
    """Return True for automated Maven release bookkeeping commits."""
    return subject.startswith(_RELEASE_BOOKKEEPING_PREFIXES)


def _merged_tags(repo, ref):
    return [t.strip() for t in git_text(repo, 'tag', '--merged', ref, '--sort=-version:refname').splitlines()
            if t.strip()]


def _latest_java_release_baseline(repo, ref, merged_tags, artifact_id=None, subdir=''):
    """Return the latest release tag (or prepare-release commit SHA) reachable from ref."""
    if subdir:
        if artifact_id:
            prefix = f'{artifact_id}-'
            for tag in merged_tags:
                if tag.startswith(prefix) and tag[len(prefix):len(prefix) + 1].isdigit():
                    return tag
        pom_path = f'{subdir}/pom.xml'
    else:
        for tag in merged_tags:
            if _SEMVER_TAG_RE.match(tag):
                return tag
        if artifact_id:
            prefix = f'{artifact_id}-'
            for tag in merged_tags:
                if tag.startswith(prefix) and tag[len(prefix):len(prefix) + 1].isdigit():
                    return tag
        pom_path = 'pom.xml'

    sha = git_text(
        repo, 'log', '-n', '1', '--format=%H',
        '--grep=^\\[maven-release-plugin\\] prepare release ',
        ref, '--', pom_path,
    ).strip()
    return sha or None


def unreleased_commits(repo, baseline, ref, subdir='', exclude_subdirs=()):
    """Return [(sha, subject), ...] of runtime commits in baseline..ref."""
    if not baseline:
        return []
    args = [
        '-c', 'core.quotepath=false',
        'log', '--no-merges', '--format=%x1e%H%x1f%s', '--name-only',
        f'{baseline}..{ref}',
    ]
    if subdir:
        args.extend(['--', subdir])
    output = git_text(repo, *args)
    commits = []
    for record in output.split('\x1e'):
        record = record.strip('\r\n')
        if not record:
            continue
        lines = record.splitlines()
        if '\x1f' not in lines[0]:
            continue
        sha, subject = lines[0].split('\x1f', 1)
        if is_release_bookkeeping(subject):
            continue
        files = [line.strip() for line in lines[1:] if line.strip()]
        if exclude_subdirs:
            files = [f for f in files if not any(f.startswith(ex + '/') for ex in exclude_subdirs)]
        if any(not is_non_runtime_path(f) for f in files):
            commits.append((sha, subject))
    return commits


def _commit_date(repo, ref):
    return git_text(repo, 'log', '-1', '--format=%cs', ref).strip()


def summarize_unreleased(commits, baseline, org_repo='', branch='', subdir='', since_date=''):
    """Build template metadata for a cell with unreleased commits, or None when clean."""
    if not commits:
        return None
    label = baseline[:7] if _SHA_RE.match(baseline) else baseline
    noun = 'commit' if len(commits) == 1 else 'commits'
    header = f'{len(commits)} unreleased {noun} since {label}'
    lines = [f'{header}:']
    for sha, subject in commits[:_MAX_UNRELEASED_TOOLTIP_COMMITS]:
        lines.append(f'{sha[:7]} {subject}')
    remaining = len(commits) - _MAX_UNRELEASED_TOOLTIP_COMMITS
    if remaining > 0:
        lines.append(f'... and {remaining} more')
    compare_url = None
    commit_links = None
    if org_repo and branch:
        head_ref = urllib.parse.quote(branch, safe='/')
        if subdir:
            if len(commits) == 1:
                compare_url = f'https://github.com/{org_repo}/commit/{commits[0][0]}'
            else:
                path_ref = urllib.parse.quote(subdir, safe='/')
                query = f'?since={since_date}' if since_date else ''
                compare_url = f'https://github.com/{org_repo}/commits/{head_ref}/{path_ref}{query}'
                commit_links = [
                    {'sha': sha[:7], 'subject': subject, 'url': f'https://github.com/{org_repo}/commit/{sha}'}
                    for sha, subject in commits
                ]
        else:
            base_ref = urllib.parse.quote(baseline, safe='/')
            compare_url = f'https://github.com/{org_repo}/compare/{base_ref}...{head_ref}'
    result = {'count': len(commits), 'tooltip': '\n'.join(lines), 'compare_url': compare_url}
    if commit_links:
        result['header'] = header
        result['commits'] = commit_links
    return result


# ── Java ─────────────────────────────────────────────────────────────────────

def get_lts_branches(repo):
    lines = git_text(repo, 'branch', '-a', '--list', '*lts/*').splitlines()
    seen = set()
    for line in lines:
        name = line.strip().lstrip('* ').replace('remotes/origin/', '')
        if name.startswith('lts/'):
            seen.add(name)
    return sorted(seen)


def get_ref(repo, branch):
    for ref in (f'origin/{branch}', branch):
        try:
            return git_text(repo, 'rev-parse', ref).strip()
        except subprocess.CalledProcessError:
            pass
    raise RuntimeError(f'Cannot resolve ref for branch: {branch}')


def extract_field(text, tag, parent_fallback=False):
    """Return value of first <tag>…</tag> outside the <parent> block."""
    in_parent = False
    open_tag, close_tag = f'<{tag}>', f'</{tag}>'
    parent_val = None
    for line in text.splitlines():
        if '<parent>'  in line: in_parent = True
        if '</parent>' in line: in_parent = False; continue
        if in_parent:
            if parent_fallback and open_tag in line and close_tag in line:
                parent_val = line.split(open_tag)[1].split(close_tag)[0].strip()
            continue
        if parent_fallback and any(t in line for t in ('<dependencies>', '<build>', '<profiles>', '<reporting>')):
            break
        if open_tag in line and close_tag in line:
            val = line.split(open_tag)[1].split(close_tag)[0].strip()
            if not (parent_fallback and '${' in val):
                return val
    return parent_val


def released_version(snapshot):
    base = snapshot.removesuffix('-SNAPSHOT')
    prefix, patch = base.rsplit('.', 1)
    return f'{prefix}.{int(patch) - 1}'


def version_key(version):
    return tuple(int(part) for part in re.findall(r'\d+', version))


def _local_name(tag):
    return tag.rsplit('}', 1)[-1]


def _children(element, name):
    return [child for child in element if _local_name(child.tag) == name]


def read_pom_frameworks(pom_bytes):
    root = ET.fromstring(pom_bytes)
    usages = []
    for element in root.iter():
        if _local_name(element.tag) in ('parent', 'dependency', 'plugin'):
            fields = {_local_name(child.tag): (child.text or '').strip() for child in element}
            framework = _FRAMEWORK_GROUPS.get(fields.get('groupId'))
            if framework and fields.get('version'):
                usages.append((framework, fields['version']))
    properties = defaultdict(set)
    for block in _children(root, 'properties'):
        for prop in block:
            value = (prop.text or '').strip()
            if value:
                properties[_local_name(prop.tag)].add(value)
    return usages, properties


def resolve_version(value, file_properties, module_properties):
    match = _PROPERTY_REF.fullmatch(value)
    if not match:
        return set() if '${' in value else {value}
    name = match.group(1)
    candidates = file_properties.get(name) or module_properties.get(name) or set()
    return {candidate for candidate in candidates if '${' not in candidate}


@lru_cache(maxsize=None)
def spring_framework_version(tab, boot_version):
    url = SPRING_BOOT_BOM_URL.format(urllib.parse.quote(boot_version))
    text = None
    for attempt in range(1, SPRING_BOOT_BOM_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                text = response.read().decode('utf-8', errors='replace')
            break
        except (OSError, ValueError) as e:
            print(f'  WARNING: failed to read {url} (attempt {attempt} of {SPRING_BOOT_BOM_ATTEMPTS}): {e}',
                  file=sys.stderr)
            if attempt < SPRING_BOOT_BOM_ATTEMPTS:
                time.sleep(SPRING_BOOT_BOM_RETRY_DELAY)
    version = None
    if text is not None:
        match = re.search(r'<spring-framework\.version>\s*([^<]*?)\s*</spring-framework\.version>', text)
        version = match.group(1) if match else None
        if not version:
            print(f'  WARNING: no spring-framework.version in {url}', file=sys.stderr)
    if not version:
        record_error(tab, f'failed to read the Spring Framework version of Spring Boot {boot_version}')
    return version


def with_derived_spring_framework(tab, modules_data):
    result = {}
    unknown = set()
    for module, d in modules_data.items():
        frameworks = {framework: set(versions) for framework, versions in d['frameworks'].items()}
        if not frameworks.get(SPRING_FRAMEWORK):
            for boot_version in frameworks.get(SPRING_BOOT, ()):
                spring_version = spring_framework_version(tab, boot_version)
                if spring_version:
                    frameworks.setdefault(SPRING_FRAMEWORK, set()).add(spring_version)
                else:
                    unknown.add(SPRING_FRAMEWORK)
        result[module] = frameworks
    return result, unknown


def summarize_frameworks(module_frameworks, unknown_frameworks):
    declared = {framework: defaultdict(set) for framework in FRAMEWORKS}
    for module, frameworks in module_frameworks.items():
        for framework, versions in frameworks.items():
            for version in versions:
                declared[framework][version].add(module)
    summary = {}
    for framework, by_version in declared.items():
        if framework in unknown_frameworks:
            summary[framework] = {'unknown': True}
            continue
        if not by_version:
            continue
        versions = sorted(by_version, key=version_key, reverse=True)
        summary[framework] = {
            'version': versions[0],
            'conflict': len(versions) > 1,
            'tooltip': '\n'.join(f'{v}: {", ".join(sorted(by_version[v]))}' for v in versions),
        }
    return summary


def _has_own_version(pom_text):
    in_parent = False
    for line in pom_text.splitlines():
        if '<parent>' in line:
            in_parent = True
        elif '</parent>' in line:
            in_parent = False
        elif in_parent:
            continue
        elif any(t in line for t in ('<dependencies>', '<dependencyManagement>', '<build>', '<profiles>', '<reporting>')):
            return False
        elif '<version>' in line and '</version>' in line:
            return True
    return False


def is_monorepo(repo, ref, all_paths):
    top_level_poms = [p for p in all_paths if p.endswith('/pom.xml') and p.count('/') == 1]
    if not top_level_poms:
        return False
    archive = git_bytes(repo, 'archive', ref, *top_level_poms)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            f = tar.extractfile(member)
            if f is not None and _has_own_version(f.read().decode('utf-8', errors='replace')):
                return True
    return False


def collect_java_branch(repo, branch, raw_version=False, org_repo=''):
    ref = get_ref(repo, branch)
    all_paths = git_text(repo, 'ls-tree', '-r', '--name-only', ref).splitlines()
    problems = []
    if is_monorepo(repo, ref, all_paths):
        data = _collect_monorepo(repo, ref, all_paths, raw_version, problems, org_repo=org_repo, branch=branch)
    else:
        data = _collect_product(repo, ref, all_paths, raw_version, problems, org_repo=org_repo, branch=branch)
    return data, problems


def _read_artifact(member_name, content, problems):
    artifact_id = extract_field(content, 'artifactId')
    if not artifact_id:
        problems.append(f'{member_name}: no artifactId in pom.xml')
        return None
    group_id = extract_field(content, 'groupId', parent_fallback=True)
    if not group_id:
        problems.append(f'{member_name}: no groupId in pom.xml')
        return artifact_id
    return f'{group_id}:{artifact_id}'


def _module_version(module, root_version, root_pom_reported, raw_version, problems):
    if not root_version:
        if not root_pom_reported:
            problems.append(f'module {module}: no version found')
        return None
    if '-SNAPSHOT' not in root_version:
        problems.append(f'module {module}: version {root_version} is not a -SNAPSHOT version')
        return None
    return root_version if raw_version else released_version(root_version)


def _module_frameworks(poms, problems):
    module_properties = defaultdict(set)
    for _, _, file_properties in poms:
        for name, values in file_properties.items():
            module_properties[name].update(values)
    frameworks = defaultdict(set)
    for path, usages, file_properties in poms:
        for framework, value in usages:
            versions = resolve_version(value, file_properties, module_properties)
            if versions:
                frameworks[framework].update(versions)
            else:
                problems.append(f'{path}: cannot resolve the {framework} version {value}')
    return frameworks


def _collect_monorepo(repo, ref, all_paths, raw_version, problems, org_repo='', branch=''):
    pom_paths = [p for p in all_paths if p.endswith('pom.xml') and '/' in p]
    if not pom_paths:
        return {}
    archive = git_bytes(repo, 'archive', ref, *pom_paths)
    data = {}
    root_versions = {}
    root_artifact_ids = {}
    reported_roots = set()
    module_poms = defaultdict(list)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            f = tar.extractfile(member)
            if f is None:
                continue
            raw     = f.read()
            content = raw.decode('utf-8', errors='replace')
            parts   = member.name.split('/')
            module  = parts[0]
            if 'src' not in parts:
                try:
                    module_poms[module].append((member.name, *read_pom_frameworks(raw)))
                except ET.ParseError:
                    problems.append(f'{member.name}: cannot parse pom.xml')
            artifact = _read_artifact(member.name, content, problems)
            if artifact is None:
                if len(parts) == 2:
                    reported_roots.add(module)
                continue
            if module not in data:
                data[module] = {'version': None, 'artifacts': set()}
            data[module]['artifacts'].add(artifact)
            if len(parts) == 2:
                root_versions[module] = extract_field(content, 'version')
                root_artifact_ids[module] = extract_field(content, 'artifactId')
    merged_tags = _merged_tags(repo, ref)
    for module, d in data.items():
        d['version'] = _module_version(module, root_versions.get(module), module in reported_roots,
                                       raw_version, problems)
        d['frameworks'] = _module_frameworks(module_poms[module], problems)
        if d['version']:
            baseline = _latest_java_release_baseline(
                repo, ref, merged_tags, artifact_id=root_artifact_ids.get(module), subdir=module)
            commits = unreleased_commits(repo, baseline, ref, subdir=module)
            since_date = _commit_date(repo, baseline) if len(commits) > 1 and baseline else ''
            d['unreleased'] = summarize_unreleased(
                commits, baseline, org_repo=org_repo, branch=branch, subdir=module, since_date=since_date)
        else:
            d['unreleased'] = None
    return data


def _collect_product(repo, ref, all_paths, raw_version, problems, org_repo='', branch=''):
    pom_paths = [p for p in all_paths if p == 'pom.xml' or
                 (p.endswith('pom.xml') and p.count('/') == 1)]
    if not pom_paths:
        return {}
    archive = git_bytes(repo, 'archive', ref, *pom_paths)
    module_name = Path(repo).name
    root_version = None
    root_artifact_id = None
    root_pom_reported = False
    artifacts = set()
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            f = tar.extractfile(member)
            if f is None:
                continue
            content = f.read().decode('utf-8', errors='replace')
            artifact = _read_artifact(member.name, content, problems)
            if artifact is None:
                root_pom_reported = root_pom_reported or member.name == 'pom.xml'
                continue
            artifacts.add(artifact)
            if member.name == 'pom.xml':
                root_version = extract_field(content, 'version')
                root_artifact_id = extract_field(content, 'artifactId')
    version = _module_version(module_name, root_version, root_pom_reported, raw_version, problems)
    unreleased = None
    if version:
        merged_tags = _merged_tags(repo, ref)
        baseline = _latest_java_release_baseline(repo, ref, merged_tags, artifact_id=root_artifact_id)
        commits = unreleased_commits(repo, baseline, ref)
        unreleased = summarize_unreleased(commits, baseline, org_repo=org_repo, branch=branch)
    return {module_name: {'version': version, 'artifacts': artifacts, 'frameworks': {}, 'unreleased': unreleased}}


def _clone_java_repos(tab, org_repos, token, tmpdir):
    cloned = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_clone_repo, r, token, tmpdir): r for r in org_repos}
        for fut in concurrent.futures.as_completed(futures):
            org_repo = futures[fut]
            try:
                cloned[org_repo] = fut.result()
            except subprocess.CalledProcessError as e:
                print(f'  WARNING: failed to clone {org_repo}: exit code {e.returncode}', file=sys.stderr)
                record_error(tab, f'{org_repo}: failed to clone the repository')
    return [(r, cloned[r]) for r in org_repos if r in cloned]


def collect_java(tab, repos_file, token):
    org_repos = read_repos_file(repos_file)
    if not org_repos:
        print('No repos found in Java repos file.', file=sys.stderr)
        record_error(tab, 'no repositories in the config')
        return None

    print(f'Java: cloning {len(org_repos)} repositories...')
    with tempfile.TemporaryDirectory(prefix='java-repos-') as tmpdir:
        repos = _clone_java_repos(tab, org_repos, token, tmpdir)
        return _collect_java_from_clones(tab, org_repos, repos)


def _collect_java_branch_or_record(tab, org_repo, repo, branch, raw_version=False):
    try:
        data, problems = collect_java_branch(repo, branch, raw_version=raw_version, org_repo=org_repo)
    except RuntimeError:
        return {}
    except subprocess.CalledProcessError:
        print(f'  WARNING: failed to read branch {branch} of {org_repo}', file=sys.stderr)
        record_error(tab, f'{org_repo}: failed to read branch {branch}')
        return {}
    for problem in problems:
        print(f'  WARNING: {org_repo}: branch {branch}: {problem}', file=sys.stderr)
        record_error(tab, f'{org_repo}: branch {branch}: {problem}')
    return data


def _readable_java_repos(tab, repos):
    readable = []
    for org_repo, repo in repos:
        try:
            readable.append((org_repo, repo, get_lts_branches(repo)))
        except subprocess.CalledProcessError:
            print(f'  WARNING: failed to read {org_repo}', file=sys.stderr)
            record_error(tab, f'{org_repo}: failed to read the repository')
    return readable


def _collect_java_from_clones(tab, org_repos, repos):
    readable = _readable_java_repos(tab, repos)
    repos = [(org_repo, repo) for org_repo, repo, _ in readable]
    all_branch_sets = [set(lts_branches) for _, _, lts_branches in readable]
    branches = sorted(set().union(*all_branch_sets))
    if not branches:
        print('No lts/* branches found in Java repos.', file=sys.stderr)
        if repos:
            record_error(tab, 'no lts/* branches found')
        return None
    print(f'Java: collecting from branches: {", ".join(branches)}')

    all_artifacts = defaultdict(set)
    versions = {}
    branch_artifacts = {}
    unreleased = {}
    frameworks = {}
    for branch in branches:
        branch_data = {}
        for org_repo, repo in repos:
            branch_data.update(_collect_java_branch_or_record(tab, org_repo, repo, branch))
        versions[branch] = {m: d['version'] for m, d in branch_data.items()}
        branch_artifacts[branch] = {m: d['artifacts'] for m, d in branch_data.items()}
        unreleased[branch] = {m: d['unreleased'] for m, d in branch_data.items() if d.get('unreleased')}
        frameworks[branch] = summarize_frameworks(*with_derived_spring_framework(tab, branch_data))
        for module, d in branch_data.items():
            all_artifacts[module].update(d['artifacts'])

    print('Java: collecting SNAPSHOT versions from main...')
    main_data = {}
    for org_repo, repo in repos:
        main_data.update(_collect_java_branch_or_record(tab, org_repo, repo, 'main', raw_version=True))
    main_versions = {m: d['version'] for m, d in main_data.items()}
    main_artifacts = {m: d['artifacts'] for m, d in main_data.items()}
    main_unreleased = {m: d['unreleased'] for m, d in main_data.items() if d.get('unreleased')}
    main_frameworks = summarize_frameworks(*with_derived_spring_framework(tab, main_data))
    for module, d in main_data.items():
        all_artifacts[module].update(d['artifacts'])

    file_order = {r.split('/')[-1]: i for i, r in enumerate(org_repos)}
    modules    = sorted(all_artifacts, key=lambda m: file_order.get(m, len(file_order)))
    artifacts  = {m: sorted(all_artifacts[m]) for m in modules}
    framework_rows = [f for f in FRAMEWORKS
                      if f in main_frameworks or any(f in summary for summary in frameworks.values())]
    return dict(branches=branches, modules=modules, artifacts=artifacts,
                versions=versions, main_versions=main_versions,
                branch_artifacts=branch_artifacts, main_artifacts=main_artifacts,
                unreleased=unreleased, main_unreleased=main_unreleased,
                frameworks=frameworks, main_frameworks=main_frameworks, framework_rows=framework_rows)


# ── Go ───────────────────────────────────────────────────────────────────────

def _find_go_modules(repo, ref):
    """Return list of (subdir, module_path) for every go.mod found at ref.

    subdir is the directory containing go.mod (empty string for root).
    All go.mod files are returned without filtering.
    """
    if ref is None:
        return []
    all_paths = git_text(repo, 'ls-tree', '-r', '--name-only', ref).splitlines()
    go_mods = sorted(
        [p for p in all_paths if p == 'go.mod' or p.endswith('/go.mod')],
        key=lambda p: p.count('/'),
    )
    modules = []
    for go_mod_path in go_mods:
        subdir = go_mod_path[:-len('/go.mod')] if '/' in go_mod_path else ''
        content = git_text(repo, 'show', f'{ref}:{go_mod_path}')
        for line in content.splitlines():
            if line.startswith('module '):
                mod_path = line.split(None, 1)[1].strip()
                modules.append((subdir, mod_path))
                break
    return modules


def _module_major(module_path):
    """Major version from the /vN suffix of a module path, or None when the path has no /vN suffix with N >= 2."""
    match = re.search(r'/v(\d+)$', module_path)
    if match and int(match.group(1)) >= 2:
        return int(match.group(1))
    return None


def _latest_semver_tag(repo, ref, subdir='', major=None):
    """Latest semver tag reachable from ref, optionally scoped to a subdir and to a major version.

    For a subdir module, tags look like 'subdir/vX.Y.Z'; the returned value
    strips the prefix and returns 'vX.Y.Z'. When major is set, only tags
    'v<major>.Y.Z' match.
    """
    tags = git_text(repo, 'tag', '--merged', ref, '--sort=-version:refname').splitlines()
    for tag in tags:
        tag = tag.strip()
        if subdir:
            if not tag.startswith(subdir + '/'):
                continue
            version = tag[len(subdir) + 1:]
        else:
            version = tag
        if not (version.startswith('v') and version[1:2].isdigit()):
            continue
        if major is not None and not version.startswith(f'v{major}.'):
            continue
        return version
    return None


def _collect_one_go_repo(tab, org_repo, token, tmpdir):
    """Return list of (module_path, branch_versions, main_version, branch_unreleased, main_unreleased) for each module
    path declared by a go.mod on any LTS branch or on the main ref."""
    try:
        repo = _clone_repo(org_repo, token, tmpdir)
    except subprocess.CalledProcessError as e:
        print(f'  WARNING: failed to clone {org_repo}: exit code {e.returncode}', file=sys.stderr)
        record_error(tab, f'{org_repo}: failed to clone the repository')
        return []

    try:
        branches  = get_lts_branches(repo)
        main_ref  = next(
            (r for r in ('origin/main', 'origin/master') if ref_exists(repo, r)),
            None,
        )
        refs = [(branch, f'origin/{branch}') for branch in branches]
        if main_ref:
            refs.append((None, main_ref))

        modules = {}
        read_failed = False
        for branch, ref in refs:
            branch_name = branch or ref.removeprefix('origin/')
            try:
                go_modules = _find_go_modules(repo, ref)
                all_subdirs = [s for s, _ in go_modules if s]
                found = []
                for subdir, module_path in go_modules:
                    tag = _latest_semver_tag(repo, ref, subdir=subdir, major=_module_major(module_path))
                    unrel = None
                    if tag:
                        full_tag = f'{subdir}/{tag}' if subdir else tag
                        exclude = tuple(
                            s for s in all_subdirs
                            if s != subdir and (not subdir or s.startswith(subdir + '/'))
                        )
                        commits = unreleased_commits(repo, full_tag, ref, subdir=subdir, exclude_subdirs=exclude)
                        since_date = _commit_date(repo, full_tag) if subdir and len(commits) > 1 else ''
                        unrel = summarize_unreleased(
                            commits, full_tag, org_repo=org_repo, branch=branch_name,
                            subdir=subdir, since_date=since_date)
                    found.append((subdir, module_path, tag, unrel))
            except subprocess.CalledProcessError:
                print(f'  WARNING: failed to read branch {branch_name} of {org_repo}', file=sys.stderr)
                record_error(tab, f'{org_repo}: failed to read branch {branch_name}')
                read_failed = True
                continue
            for subdir, module_path, tag, unrel in found:
                module = modules.setdefault(
                    module_path, {
                        'subdir': subdir,
                        'branch_versions': {},
                        'main_version': None,
                        'branch_unreleased': {},
                        'main_unreleased': None,
                    })
                major = _module_major(module_path)
                if not tag:
                    if major is None:
                        continue
                    tag = NOT_PUBLISHED
                if branch is None:
                    module['main_version'] = tag
                    if unrel:
                        module['main_unreleased'] = unrel
                else:
                    module['branch_versions'][branch] = tag
                    if unrel:
                        module['branch_unreleased'][branch] = unrel

        if not modules and not read_failed:
            record_error(tab, f'{org_repo}: no go.mod found')

        def order(item):
            module_path, module = item
            go_mod_path = f"{module['subdir']}/go.mod" if module['subdir'] else 'go.mod'
            return go_mod_path.count('/'), go_mod_path, module_path

        return [
            (module_path, module['branch_versions'], module['main_version'],
             module['branch_unreleased'], module['main_unreleased'])
            for module_path, module in sorted(modules.items(), key=order)
        ]
    except Exception as e:
        print(f'  WARNING: failed to collect data from {org_repo}: {e}', file=sys.stderr)
        record_error(tab, f'{org_repo}: failed to read the repository')
        return []


def collect_go(tab, repos_file, token):
    org_repos = read_repos_file(repos_file)
    if not org_repos:
        record_error(tab, 'no repositories in the config')
        return None
    print(f'Go: cloning {len(org_repos)} repositories...')

    # results: {repo_name: [(module_path, branch_versions, main_version, branch_unreleased, main_unreleased), ...]}
    raw: dict[str, list] = {}
    with tempfile.TemporaryDirectory(prefix='go-repos-') as tmpdir:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futures = {
                pool.submit(_collect_one_go_repo, tab, r, token, tmpdir): r
                for r in org_repos
            }
            for fut in concurrent.futures.as_completed(futures):
                org_repo = futures[fut]
                try:
                    entries = fut.result()
                except Exception as e:
                    print(f'  WARNING: unexpected error for {org_repo}: {e}', file=sys.stderr)
                    record_error(tab, f'{org_repo}: failed to read the repository')
                    entries = []
                if entries:
                    repo_name = org_repo.split('/')[-1]
                    raw[repo_name] = entries

    # Collect all_branches from entries
    all_branches: set[str] = set()
    for org_repo in org_repos:
        repo_name = org_repo.split('/')[-1]
        if repo_name in raw:
            for _, bv, _, _, _ in raw[repo_name]:
                all_branches.update(b for b, v in bv.items() if v != NOT_PUBLISHED)

    file_order      = {r.split('/')[-1]: i for i, r in enumerate(org_repos)}
    branches_sorted = sorted(all_branches)
    repos_sorted    = sorted(raw.keys(), key=lambda r: file_order.get(r, len(file_order)))
    print(f'Go: found branches: {", ".join(branches_sorted) or "(none)"}')

    if not repos_sorted:
        return None

    repo_modules    = {r: [mod for mod, _, _, _, _ in raw[r]] for r in repos_sorted}
    versions        = defaultdict(dict)
    main_versions   = {}
    unreleased      = defaultdict(dict)
    main_unreleased = {}
    for repo_name in repos_sorted:
        for mod_path, branch_versions, main_version, branch_unrel, main_unrel in raw[repo_name]:
            for branch, ver in branch_versions.items():
                versions[branch][mod_path] = ver
            if main_version:
                main_versions[mod_path] = main_version
            for branch, info in branch_unrel.items():
                unreleased[branch][mod_path] = info
            if main_unrel:
                main_unreleased[mod_path] = main_unrel

    return dict(branches=branches_sorted, repos=repos_sorted,
                repo_modules=repo_modules, versions=dict(versions),
                main_versions=main_versions, unreleased=dict(unreleased),
                main_unreleased=main_unreleased)


# ── Export files ─────────────────────────────────────────────────────────────

def export_filename(branch):
    return branch.replace('/', '_') + '.txt'


def write_java_export_files(java_data, output_dir, prefix):
    branches      = java_data['branches']
    modules       = java_data['modules']
    artifacts     = java_data['artifacts']
    versions      = java_data['versions']
    main_versions = java_data['main_versions']
    branch_artifacts = java_data['branch_artifacts']
    main_artifacts   = java_data['main_artifacts']

    def write(filename, ver_map, art_map):
        lines = []
        for module in modules:
            ver = ver_map.get(module)
            if ver:
                present = art_map.get(module, set())
                lines.extend(f'{artifact}:{ver}' for artifact in artifacts[module] if artifact in present)
        (output_dir / filename).write_text(''.join(f'{line}\n' for line in lines), encoding='utf-8')

    for branch in branches:
        write(prefix + export_filename(branch), versions.get(branch, {}), branch_artifacts.get(branch, {}))
    write(prefix + 'main_snapshot.txt', main_versions, main_artifacts)


def write_go_export_files(go_data, output_dir, prefix):
    branches      = go_data['branches']
    repos         = go_data['repos']
    repo_modules  = go_data['repo_modules']
    versions      = go_data['versions']
    main_versions = go_data['main_versions']

    def write(filename, ver_map):
        lines = []
        for repo in repos:
            for mod_path in repo_modules[repo]:
                ver = ver_map.get(mod_path)
                if ver:
                    lines.append(f'{mod_path}@{ver}')
        (output_dir / filename).write_text(''.join(f'{line}\n' for line in lines), encoding='utf-8')

    for branch in branches:
        write(prefix + export_filename(branch), versions.get(branch, {}))
    write(prefix + 'main.txt', main_versions)


# ── HTML ─────────────────────────────────────────────────────────────────────

def write_errors_file(output_dir):
    errors_path = output_dir / ERRORS_FILE
    if _errors:
        errors_path.write_text(''.join(f'{line}\n' for line in sorted(_errors)), encoding='utf-8')
    else:
        errors_path.unlink(missing_ok=True)


def generate_html(java_libs_data, java_services_data, go_libs_data, go_services_data, output_path):
    env = Environment(
        loader=FileSystemLoader(_SCRIPT_DIR),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    errors_path = output_path.parent / ERRORS_FILE
    errors = errors_path.read_text(encoding='utf-8').splitlines() if errors_path.exists() else []
    html = env.get_template('report.html.j2').render(
        errors=errors,
        ts=datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
        java_libs=java_libs_data,
        java_services=java_services_data,
        go_libs=go_libs_data,
        go_services=go_services_data,
        not_published=NOT_PUBLISHED,
    )
    output_path.write_text(html, encoding='utf-8')


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'output', nargs='?', default='versions-report.html',
        help='output HTML file (default: versions-report.html)',
    )
    parser.add_argument('--java-libs-repos',     metavar='FILE')
    parser.add_argument('--java-services-repos',  metavar='FILE')
    parser.add_argument('--go-libs-repos',        metavar='FILE')
    parser.add_argument('--go-services-repos',    metavar='FILE')
    args = parser.parse_args()

    if not any([args.java_libs_repos, args.java_services_repos,
                args.go_libs_repos, args.go_services_repos]):
        parser.error('specify at least one of --java-libs-repos, --java-services-repos, '
                     '--go-libs-repos, --go-services-repos')

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    token = os.environ.get('GH_TOKEN', '')
    if not token:
        print('WARNING: GH_TOKEN not set; repo cloning may fail', file=sys.stderr)

    java_libs_data = java_services_data = None
    if args.java_libs_repos:
        java_libs_data = collect_java('Java Libs', args.java_libs_repos, token)
        if java_libs_data:
            java_libs_data['export_prefix'] = 'java_libs_'
    if args.java_services_repos:
        java_services_data = collect_java('Java Services', args.java_services_repos, token)
        if java_services_data:
            java_services_data['export_prefix'] = 'java_services_'

    go_libs_data = go_services_data = None
    if args.go_libs_repos:
        go_libs_data = collect_go('Go Libs', args.go_libs_repos, token)
        if go_libs_data:
            go_libs_data['export_prefix'] = 'go_libs_'
    if args.go_services_repos:
        go_services_data = collect_go('Go Services', args.go_services_repos, token)
        if go_services_data:
            go_services_data['export_prefix'] = 'go_services_'

    write_errors_file(output.parent)

    if not any([java_libs_data, java_services_data, go_libs_data, go_services_data]):
        print('ERROR: no data collected from any repository.', file=sys.stderr)
        sys.exit(1)

    for data in (java_libs_data, java_services_data):
        if data:
            write_java_export_files(data, output.parent, data['export_prefix'])
    for data in (go_libs_data, go_services_data):
        if data:
            write_go_export_files(data, output.parent, data['export_prefix'])

    generate_html(java_libs_data, java_services_data, go_libs_data, go_services_data, output)
    print(f'Report written to: {output}')


if __name__ == '__main__':
    main()
