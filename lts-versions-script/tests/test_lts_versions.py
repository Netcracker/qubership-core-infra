import contextlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT = Path(__file__).resolve().parent.parent / 'lts-versions.py'
_spec = importlib.util.spec_from_file_location('lts_versions', _SCRIPT)
lts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lts)

_GIT_ENV = {**os.environ, 'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.com',
            'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.com'}

SPRING_FRAMEWORK_OF_BOOT = {'3.5.9': '6.2.15', '4.1.1': '7.0.9', '4.1.2': '7.0.10'}


def git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, env=_GIT_ENV)


def commit(repo, files, message='commit'):
    for path, content in files.items():
        target = Path(repo) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', message)


def new_origin(root, name='origin'):
    origin = Path(root) / name
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'main')
    return origin


def clone(origin, root):
    dest = Path(root) / 'clones' / origin.name
    subprocess.run(['git', 'clone', '-q', '--no-checkout', str(origin), str(dest)], check=True, capture_output=True)
    return dest


def pom(artifact_id, version=None, body='', parent=''):
    version_line = f'<version>{version}</version>' if version else ''
    return (f'<project xmlns="http://maven.apache.org/POM/4.0.0">{parent}\n'
            f'<groupId>org.qubership</groupId>\n<artifactId>{artifact_id}</artifactId>\n{version_line}\n'
            f'{body}</project>\n')


def dependency(group_id, artifact_id, version):
    return (f'<dependency><groupId>{group_id}</groupId><artifactId>{artifact_id}</artifactId>'
            f'<version>{version}</version></dependency>')


class LtsTestCase(unittest.TestCase):
    def setUp(self):
        lts._errors.clear()
        lookup = mock.patch.object(lts, 'spring_framework_version',
                                   side_effect=lambda tab, boot: SPRING_FRAMEWORK_OF_BOOT.get(boot))
        lookup.start()
        self.addCleanup(lookup.stop)


class ReleasedVersionTest(unittest.TestCase):
    def test_an_lts_snapshot_maps_to_the_previous_patch_release(self):
        self.assertEqual('25.3.3', lts.released_version('25.3.4-SNAPSHOT'))


class ExtractFieldTest(unittest.TestCase):
    def test_the_group_id_falls_back_to_the_parent_when_the_project_has_none(self):
        content = ('<project>\n<parent>\n<groupId>org.parent</groupId>\n</parent>\n'
                   '<artifactId>lib</artifactId>\n</project>\n')
        self.assertEqual('org.parent', lts.extract_field(content, 'groupId', parent_fallback=True))

    def test_the_artifact_id_of_the_parent_is_skipped(self):
        content = ('<project>\n<parent>\n<artifactId>parent</artifactId>\n</parent>\n'
                   '<artifactId>lib</artifactId>\n</project>\n')
        self.assertEqual('lib', lts.extract_field(content, 'artifactId'))


class ReadPomFrameworksTest(unittest.TestCase):
    def test_parents_dependencies_and_plugins_of_framework_groups_count(self):
        content = pom('lib', '1.0.0-SNAPSHOT', parent=(
            '<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>'
            '<version>4.1.1</version></parent>'), body=(
            '<properties><quarkus.version>3.33.5</quarkus.version></properties>'
            f'<dependencies>{dependency("org.springframework", "spring-core", "${spring.version}")}'
            f'{dependency("io.quarkus.platform", "quarkus-bom", "${quarkus.version}")}'
            f'{dependency("com.example", "other", "9.9.9")}'
            '<dependency><groupId>io.quarkus</groupId><artifactId>quarkus-core</artifactId></dependency>'
            '</dependencies>'
            '<build><plugins><plugin><groupId>io.quarkus</groupId><artifactId>quarkus-maven-plugin</artifactId>'
            '<version>3.33.4</version></plugin></plugins></build>'))

        usages, properties = lts.read_pom_frameworks(content.encode())

        self.assertEqual([(lts.SPRING_BOOT, '4.1.1'), (lts.SPRING_FRAMEWORK, '${spring.version}'),
                          (lts.QUARKUS, '${quarkus.version}'), (lts.QUARKUS, '3.33.4')], usages)
        self.assertEqual({'quarkus.version': {'3.33.5'}}, dict(properties))


class ResolveVersionTest(unittest.TestCase):
    def test_a_literal_is_taken_as_it_is(self):
        self.assertEqual({'4.1.2'}, lts.resolve_version('4.1.2', {}, {}))

    def test_a_property_of_the_same_pom_wins_over_the_module(self):
        self.assertEqual({'4.1.2'}, lts.resolve_version('${boot}', {'boot': {'4.1.2'}}, {'boot': {'4.1.1', '4.1.2'}}))

    def test_a_property_missing_from_the_pom_is_taken_from_the_module(self):
        self.assertEqual({'4.1.1'}, lts.resolve_version('${boot}', {}, {'boot': {'4.1.1'}}))

    def test_an_undefined_property_resolves_to_nothing(self):
        self.assertEqual(set(), lts.resolve_version('${boot}', {}, {}))

    def test_a_property_that_refers_to_another_property_resolves_to_nothing(self):
        self.assertEqual(set(), lts.resolve_version('${boot}', {'boot': {'${other}'}}, {}))


class WithDerivedSpringFrameworkTest(LtsTestCase):
    def test_a_module_without_spring_framework_gets_the_version_of_its_spring_boot(self):
        modules = {'a': {'frameworks': {lts.SPRING_BOOT: {'4.1.2'}}}}
        frameworks, unknown = lts.with_derived_spring_framework('Java Libs', modules)
        self.assertEqual({'4.1.2'}, frameworks['a'][lts.SPRING_BOOT])
        self.assertEqual({'7.0.10'}, frameworks['a'][lts.SPRING_FRAMEWORK])
        self.assertEqual(set(), unknown)

    def test_a_declared_spring_framework_is_not_replaced(self):
        modules = {'a': {'frameworks': {lts.SPRING_BOOT: {'4.1.2'}, lts.SPRING_FRAMEWORK: {'7.0.6'}}}}
        frameworks, _ = lts.with_derived_spring_framework('Java Libs', modules)
        self.assertEqual({'7.0.6'}, frameworks['a'][lts.SPRING_FRAMEWORK])

    def test_a_failed_lookup_makes_spring_framework_unknown(self):
        modules = {'known': {'frameworks': {lts.SPRING_FRAMEWORK: {'7.0.9'}}},
                   'derived': {'frameworks': {lts.SPRING_BOOT: {'4.1.2'}}},
                   'failed': {'frameworks': {lts.SPRING_BOOT: {'9.9.9'}}}}
        frameworks, unknown = lts.with_derived_spring_framework('Java Libs', modules)
        self.assertEqual({'7.0.9'}, frameworks['known'][lts.SPRING_FRAMEWORK])
        self.assertEqual({'7.0.10'}, frameworks['derived'][lts.SPRING_FRAMEWORK])
        self.assertNotIn(lts.SPRING_FRAMEWORK, frameworks['failed'])
        self.assertEqual({lts.SPRING_FRAMEWORK}, unknown)


class SummarizeFrameworksTest(unittest.TestCase):
    def test_one_version_across_modules_is_not_a_conflict(self):
        summary = lts.summarize_frameworks({'a': {lts.QUARKUS: {'3.33.5'}}, 'b': {lts.QUARKUS: {'3.33.5'}}}, set())
        self.assertEqual({'version': '3.33.5', 'conflict': False, 'tooltip': '3.33.5: a, b'}, summary[lts.QUARKUS])

    def test_different_versions_are_a_conflict_listed_highest_first(self):
        summary = lts.summarize_frameworks({'a': {lts.SPRING_BOOT: {'4.1.9'}}, 'b': {lts.SPRING_BOOT: {'4.1.10'}}},
                                           set())
        self.assertEqual({'version': '4.1.10', 'conflict': True, 'tooltip': '4.1.10: b\n4.1.9: a'},
                         summary[lts.SPRING_BOOT])

    def test_an_unknown_framework_replaces_the_known_versions(self):
        summary = lts.summarize_frameworks({'a': {lts.SPRING_FRAMEWORK: {'7.0.10'}}, 'b': {}}, {lts.SPRING_FRAMEWORK})
        self.assertEqual({'unknown': True}, summary[lts.SPRING_FRAMEWORK])


class SpringFrameworkVersionTest(unittest.TestCase):
    BOM = b'<properties><spring-framework.version>7.0.10</spring-framework.version></properties>'

    def setUp(self):
        lts._errors.clear()
        lts.spring_framework_version.cache_clear()
        sleep = mock.patch.object(lts.time, 'sleep')
        sleep.start()
        self.addCleanup(sleep.stop)

    def lookup(self, responses):
        with mock.patch.object(lts.urllib.request, 'urlopen', side_effect=responses) as urlopen, \
                contextlib.redirect_stderr(io.StringIO()):
            version = lts.spring_framework_version('Java Libs', '4.1.2')
        return version, urlopen.call_count

    def test_a_failed_request_is_retried(self):
        self.assertEqual(('7.0.10', 2), self.lookup([OSError('timed out'), io.BytesIO(self.BOM)]))
        self.assertEqual([], lts._errors)

    def test_the_version_is_unknown_when_every_attempt_fails(self):
        self.assertEqual((None, 3), self.lookup([OSError('timed out')] * 3))
        self.assertEqual(['Java Libs: failed to read the Spring Framework version of Spring Boot 4.1.2'], lts._errors)


class CollectJavaTest(unittest.TestCase):
    """A set of libraries with two modules on main and one on lts/25.3, and a single-product service."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as root:
            repos = [('Netcracker/libs', cls.build_libs(root)), ('Netcracker/service', cls.build_service(root))]
            lts._errors.clear()
            with mock.patch.object(lts, 'spring_framework_version',
                                   side_effect=lambda tab, boot: SPRING_FRAMEWORK_OF_BOOT.get(boot)), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                cls.data = lts._collect_java_from_clones('Java Libs', [name for name, _ in repos], repos)
            cls.errors = list(lts._errors)

    @staticmethod
    def build_libs(root):
        origin = new_origin(root, 'libs')
        commit(origin, {
            'core-a/pom.xml': pom('core-a-parent', '1.0.4-SNAPSHOT', body=(
                '<properties><spring.version>6.2.15</spring.version></properties>'
                f'<dependencies>{dependency("org.springframework", "spring-core", "${spring.version}")}'
                f'{dependency("org.springframework.boot", "spring-boot", "3.5.9")}</dependencies>')),
        })
        git(origin, 'branch', 'lts/25.3')
        commit(origin, {
            'core-a/pom.xml': pom('core-a-parent', '2.0.0-SNAPSHOT', body=(
                '<properties><spring-boot.version>4.1.2</spring-boot.version></properties>'
                '<dependencyManagement><dependencies>'
                f'{dependency("org.springframework.boot", "spring-boot-dependencies", "${spring-boot.version}")}'
                '</dependencies></dependencyManagement>')),
            'core-a/core-a-impl/pom.xml': pom('core-a-impl'),
            'core-b/pom.xml': pom('core-b', '3.0.0-SNAPSHOT', parent=(
                '<parent><groupId>org.springframework.boot</groupId>'
                '<artifactId>spring-boot-starter-parent</artifactId><version>4.1.1</version></parent>'), body=(
                f'<dependencies>{dependency("io.quarkus", "quarkus-core", "${quarkus.version}")}</dependencies>')),
            'core-b/src/it/sample/pom.xml': pom('sample', parent=(
                '<parent><groupId>org.springframework.boot</groupId>'
                '<artifactId>spring-boot-starter-parent</artifactId><version>2.7.0</version></parent>')),
        })
        return clone(origin, root)

    @staticmethod
    def build_service(root):
        origin = new_origin(root, 'service')
        commit(origin, {'pom.xml': pom('service', '5.0.1-SNAPSHOT', parent=(
            '<parent><groupId>org.springframework.boot</groupId>'
            '<artifactId>spring-boot-starter-parent</artifactId><version>3.5.9</version></parent>'))})
        return clone(origin, root)

    def test_lts_columns_show_the_released_version_and_main_the_snapshot(self):
        self.assertEqual(['lts/25.3'], self.data['branches'])
        self.assertEqual({'core-a': '1.0.3'}, self.data['versions']['lts/25.3'])
        self.assertEqual({'core-a': '2.0.0-SNAPSHOT', 'core-b': '3.0.0-SNAPSHOT', 'service': '5.0.1-SNAPSHOT'},
                         self.data['main_versions'])

    def test_artifacts_are_listed_per_module(self):
        self.assertEqual({'core-a': ['org.qubership:core-a-impl', 'org.qubership:core-a-parent'],
                          'core-b': ['org.qubership:core-b', 'org.qubership:sample'],
                          'service': ['org.qubership:service']}, self.data['artifacts'])

    def test_a_spring_framework_version_set_through_a_property_is_kept(self):
        frameworks = self.data['frameworks']['lts/25.3']
        self.assertEqual('3.5.9', frameworks[lts.SPRING_BOOT]['version'])
        self.assertEqual({'version': '6.2.15', 'conflict': False, 'tooltip': '6.2.15: core-a'},
                         frameworks[lts.SPRING_FRAMEWORK])

    def test_modules_of_a_set_of_libraries_with_different_versions_conflict_on_main(self):
        frameworks = self.data['main_frameworks']
        self.assertEqual({'version': '4.1.2', 'conflict': True, 'tooltip': '4.1.2: core-a\n4.1.1: core-b'},
                         frameworks[lts.SPRING_BOOT])
        self.assertEqual({'version': '7.0.10', 'conflict': True, 'tooltip': '7.0.10: core-a\n7.0.9: core-b'},
                         frameworks[lts.SPRING_FRAMEWORK])

    def test_frameworks_have_rows_only_when_a_column_declares_them(self):
        self.assertEqual([lts.SPRING_BOOT, lts.SPRING_FRAMEWORK], self.data['framework_rows'])

    def test_the_export_file_of_a_branch_lists_its_artifacts_with_the_version(self):
        with tempfile.TemporaryDirectory() as out:
            lts.write_java_export_files(self.data, Path(out), 'java_libs_')
            self.assertEqual('org.qubership:core-a-parent:1.0.3\n',
                             (Path(out) / 'java_libs_lts_25.3.txt').read_text(encoding='utf-8'))

    def test_an_undefined_version_property_is_recorded_and_adds_no_row(self):
        self.assertEqual(['Java Libs: Netcracker/libs: branch main: core-b/pom.xml: '
                          'cannot resolve the Quarkus version ${quarkus.version}'], self.errors)
        self.assertNotIn(lts.QUARKUS, self.data['framework_rows'])


class CollectGoRepoTest(unittest.TestCase):
    """A Go module that moved from /v2 on lts/1.0 to an untagged /v3 on main."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.origin = new_origin(cls._tmp.name)
        commit(cls.origin, {'go.mod': 'module github.com/netcracker/lib/v2\n'})
        git(cls.origin, 'checkout', '-q', '-b', 'lts/1.0')
        commit(cls.origin, {'README.md': 'fix\n'})
        git(cls.origin, 'tag', 'v2.3.1')
        git(cls.origin, 'checkout', '-q', 'main')
        commit(cls.origin, {'go.mod': 'module github.com/netcracker/lib/v3\n'})

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def setUp(self):
        lts._errors.clear()

    def test_each_module_path_gets_the_tags_of_the_branches_that_declare_it(self):
        with tempfile.TemporaryDirectory() as tmpdir, \
                mock.patch.object(lts, '_clone_repo', side_effect=lambda org_repo, token, d: clone(self.origin, d)):
            modules = lts._collect_one_go_repo('Go Libs', 'Netcracker/lib', '', tmpdir)
        self.assertEqual([('github.com/netcracker/lib/v2', {'lts/1.0': 'v2.3.1'}, None, {}, None),
                          ('github.com/netcracker/lib/v3', {}, lts.NOT_PUBLISHED, {}, None)], modules)
        self.assertEqual([], lts._errors)


class LatestSemverTagTest(unittest.TestCase):
    def test_a_subdirectory_module_takes_its_prefixed_tags_without_the_prefix(self):
        with tempfile.TemporaryDirectory() as root:
            origin = new_origin(root)
            commit(origin, {'go.mod': 'module a\n', 'sub/go.mod': 'module a/sub\n'})
            git(origin, 'tag', 'v1.5.0')
            git(origin, 'tag', 'sub/v0.2.0')
            self.assertEqual('v0.2.0', lts._latest_semver_tag(origin, 'main', subdir='sub'))


class GenerateHtmlTest(unittest.TestCase):
    def test_a_conflict_cell_has_a_tooltip_and_an_unknown_cell_has_none(self):
        java = {
            'branches': ['lts/26.4'], 'modules': [], 'artifacts': {}, 'versions': {}, 'main_versions': {},
            'branch_artifacts': {}, 'main_artifacts': {}, 'export_prefix': 'java_libs_',
            'framework_rows': [lts.SPRING_FRAMEWORK],
            'frameworks': {'lts/26.4': {lts.SPRING_FRAMEWORK: {'unknown': True}}},
            'main_frameworks': {
                lts.SPRING_FRAMEWORK: {'version': '7.0.10', 'conflict': True, 'tooltip': '7.0.10: a\n7.0.9: b'},
            },
        }
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / 'index.html'
            lts.generate_html(java, None, None, None, output)
            html = output.read_text(encoding='utf-8')
        self.assertIn('<td class="ver unknown"><span>unknown</span></td>', html)
        self.assertIn('<td class="ver conflict" title="7.0.10: a\n7.0.9: b"><span>7.0.10</span></td>', html)

    def test_unreleased_cells_render_inline_badge_tooltip_and_compare_link(self):
        java = {
            'branches': ['lts/26.4'], 'modules': ['core-a'], 'artifacts': {'core-a': ['org.qubership:core-a']},
            'versions': {'lts/26.4': {'core-a': '1.0.3'}},
            'main_versions': {'core-a': '1.0.4-SNAPSHOT'},
            'branch_artifacts': {'lts/26.4': {'core-a': {'org.qubership:core-a'}}},
            'main_artifacts': {'core-a': {'org.qubership:core-a'}},
            'unreleased': {'lts/26.4': {'core-a': {
                'count': 1, 'tooltip': '1 unreleased commit since core-a-1.0.3:\nabc1234 fix: bug',
                'compare_url': 'https://github.com/Netcracker/libs/compare/core-a-1.0.3...lts/26.4',
            }}},
            'main_unreleased': {},
            'framework_rows': [], 'frameworks': {}, 'main_frameworks': {}, 'export_prefix': 'java_libs_',
        }
        go = {
            'branches': ['lts/26.4'], 'repos': ['svc'], 'repo_modules': {'svc': ['github.com/netcracker/svc']},
            'versions': {'lts/26.4': {'github.com/netcracker/svc': 'v2.1.0'}},
            'main_versions': {'github.com/netcracker/svc': 'v2.2.0'},
            'unreleased': {},
            'main_unreleased': {'github.com/netcracker/svc': {
                'count': 2, 'tooltip': '2 unreleased commits since v2.2.0:\n1111111 fix: one\n2222222 fix: two',
                'compare_url': 'https://github.com/Netcracker/svc/compare/v2.2.0...main',
            }},
            'export_prefix': 'go_services_',
        }
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / 'index.html'
            lts.generate_html(java, None, None, go, output)
            html = output.read_text(encoding='utf-8')
        self.assertIn(
            '<th class="ver unreleased-th" title="1 module with unreleased commits">'
            'lts/26.4<span class="unrel-hdr">1</span><br>',
            html,
        )
        self.assertIn('<th class="ver snap-th">main<br><a class="dl" href="java_libs_main_snapshot.txt"', html)
        self.assertIn(
            '<th class="ver snap-th unreleased-th" title="1 module with unreleased commits">'
            'main<span class="unrel-hdr">1</span><br>',
            html,
        )
        self.assertIn(
            '<td class="ver unreleased" title="1 unreleased commit since core-a-1.0.3:\nabc1234 fix: bug">'
            '<span>1.0.3</span><a class="unrel" '
            'href="https://github.com/Netcracker/libs/compare/core-a-1.0.3...lts/26.4" '
            'target="_blank" rel="noopener">+1</a></td>',
            html,
        )
        self.assertIn(
            '<td class="ver snap unreleased" '
            'title="2 unreleased commits since v2.2.0:\n1111111 fix: one\n2222222 fix: two">'
            '<span>v2.2.0</span><a class="unrel" '
            'href="https://github.com/Netcracker/svc/compare/v2.2.0...main" '
            'target="_blank" rel="noopener">+2</a></td>',
            html,
        )

    def test_unreleased_header_pluralizes_and_renders_span_fallback_without_compare_url(self):
        java = {
            'branches': ['lts/26.4'],
            'modules': ['core-a', 'core-b'],
            'artifacts': {'core-a': ['org.qubership:core-a'], 'core-b': ['org.qubership:core-b']},
            'versions': {'lts/26.4': {'core-a': '1.0.3', 'core-b': '2.0.1'}},
            'main_versions': {},
            'branch_artifacts': {'lts/26.4': {'core-a': {'org.qubership:core-a'}, 'core-b': {'org.qubership:core-b'}}},
            'main_artifacts': {},
            'unreleased': {'lts/26.4': {
                'core-a': {'count': 1, 'tooltip': '1 unreleased commit since tag:\nabc1234 fix: a', 'compare_url': None},
                'core-b': {'count': 2, 'tooltip': '2 unreleased commits since tag:\ndef5678 fix: b', 'compare_url': None},
            }},
            'main_unreleased': {},
            'framework_rows': [], 'frameworks': {}, 'main_frameworks': {}, 'export_prefix': 'java_libs_',
        }
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / 'index.html'
            lts.generate_html(java, None, None, None, output)
            html = output.read_text(encoding='utf-8')
        self.assertIn(
            '<th class="ver unreleased-th" title="2 modules with unreleased commits">'
            'lts/26.4<span class="unrel-hdr">2</span><br>',
            html,
        )
        self.assertIn(
            '<td class="ver unreleased" title="1 unreleased commit since tag:\nabc1234 fix: a">'
            '<span>1.0.3</span><span class="unrel">+1</span></td>',
            html,
        )

    def test_multi_commit_subdir_renders_popover_button_and_per_commit_links(self):
        java = {
            'branches': ['lts/26.3'],
            'modules': ['core-a'],
            'artifacts': {'core-a': ['org.qubership:a1', 'org.qubership:a2']},
            'versions': {'lts/26.3': {'core-a': '6.1.14'}},
            'main_versions': {},
            'branch_artifacts': {'lts/26.3': {'core-a': {'org.qubership:a1', 'org.qubership:a2'}}},
            'main_artifacts': {},
            'unreleased': {'lts/26.3': {'core-a': {
                'count': 2,
                'header': '2 unreleased commits since core-a-6.1.14',
                'tooltip': '2 unreleased commits since core-a-6.1.14:\n1111111 fix: one\n2222222 fix: two',
                'compare_url': 'https://github.com/Netcracker/libs/commits/lts/26.3/core-a?since=2026-10-15',
                'commits': [
                    {'sha': '1111111', 'subject': 'fix: one', 'url': 'https://github.com/Netcracker/libs/commit/1111111'},
                    {'sha': '2222222', 'subject': 'fix: two', 'url': 'https://github.com/Netcracker/libs/commit/2222222'},
                ],
            }}},
            'main_unreleased': {},
            'framework_rows': [], 'frameworks': {}, 'main_frameworks': {}, 'export_prefix': 'java_libs_',
        }
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / 'index.html'
            lts.generate_html(java, None, None, None, output)
            html = output.read_text(encoding='utf-8')
        self.assertEqual(2, html.count('<button type="button" class="unrel" popovertarget="java_libs_m1-c1">+2</button>'))
        self.assertEqual(1, html.count('<div id="java_libs_m1-c1" popover class="unrel-pop">'))
        self.assertIn('href="https://github.com/Netcracker/libs/commit/1111111"', html)
        self.assertIn('href="https://github.com/Netcracker/libs/commit/2222222"', html)
        self.assertIn('href="https://github.com/Netcracker/libs/commits/lts/26.3/core-a?since=2026-10-15"', html)


class NonRuntimePathTest(unittest.TestCase):
    def test_ci_docs_and_metadata_paths_are_non_runtime(self):
        for path in (
            '.github/workflows/ci.yaml',
            './.github/workflows/ci.yaml',
            'docs/guide.png',
            'core-utils/doc/diagram.svg',
            'README.md',
            'core-utils/CHANGELOG.md',
            'renovate.json',
            '.gitignore',
            '.qubership/settings.yaml',
            'LICENSE',
            '.markdownlint.json',
        ):
            self.assertTrue(lts.is_non_runtime_path(path), f'expected non-runtime: {path}')

    def test_code_build_and_test_paths_are_runtime(self):
        for path in (
            'core-utils/src/main/java/TlsUtils.java',
            './src/Main.java',
            'core-utils/pom.xml',
            'go.mod',
            'Dockerfile',
            'helm/templates/deployment.yaml',
            'pkg/handler_test.go',
            'src/main/resources/banner.txt',
        ):
            self.assertFalse(lts.is_non_runtime_path(path), f'expected runtime: {path}')


class SummarizeUnreleasedTest(unittest.TestCase):
    def test_empty_commits_return_none(self):
        self.assertIsNone(lts.summarize_unreleased([], 'v1.0.0', 'Netcracker/repo', 'main'))

    def test_tooltip_truncates_at_twenty_commits_and_shortens_sha_baselines(self):
        sha = 'a' * 40
        exact = lts.summarize_unreleased([(f'{i:07x}', f'fix: change {i}') for i in range(20)],
                                         sha, 'Netcracker/repo', 'lts/26.4')
        exact_lines = exact['tooltip'].splitlines()
        self.assertEqual(20, exact['count'])
        self.assertEqual(21, len(exact_lines))
        self.assertEqual('20 unreleased commits since aaaaaaa:', exact_lines[0])
        self.assertEqual('0000013 fix: change 19', exact_lines[-1])

        over = lts.summarize_unreleased([(f'{i:07x}', f'fix: change {i}') for i in range(21)],
                                        sha, 'Netcracker/repo', 'lts/26.4')
        over_lines = over['tooltip'].splitlines()
        self.assertEqual(21, over['count'])
        self.assertEqual(22, len(over_lines))
        self.assertEqual('21 unreleased commits since aaaaaaa:', over_lines[0])
        self.assertEqual('... and 1 more', over_lines[-1])
        self.assertEqual(f'https://github.com/Netcracker/repo/compare/{sha}...lts/26.4', over['compare_url'])

    def test_missing_repo_or_branch_leaves_compare_url_none(self):
        summary = lts.summarize_unreleased([('1' * 40, 'fix: one')], 'v1.0.0')
        self.assertEqual(1, summary['count'])
        self.assertIsNone(summary['compare_url'])

    def test_subdir_links_to_commit_for_single_change_and_popover_with_since_for_multiple(self):
        one = lts.summarize_unreleased([('1' * 40, 'fix: one')], 'tag-1.0.0', 'Netcracker/repo', 'lts/26.4',
                                       subdir='core-a')
        self.assertEqual(f'https://github.com/Netcracker/repo/commit/{"1" * 40}', one['compare_url'])
        self.assertNotIn('commits', one)
        two = lts.summarize_unreleased([('1' * 40, 'fix: one'), ('2' * 40, 'fix: two')],
                                       'tag-1.0.0', 'Netcracker/repo', 'lts/26.4', subdir='core-a',
                                       since_date='2026-10-15')
        self.assertEqual('https://github.com/Netcracker/repo/commits/lts/26.4/core-a?since=2026-10-15',
                         two['compare_url'])
        self.assertEqual('2 unreleased commits since tag-1.0.0', two['header'])
        self.assertEqual([
            {'sha': '1111111', 'subject': 'fix: one', 'url': f'https://github.com/Netcracker/repo/commit/{"1" * 40}'},
            {'sha': '2222222', 'subject': 'fix: two', 'url': f'https://github.com/Netcracker/repo/commit/{"2" * 40}'},
        ], two['commits'])


class JavaUnreleasedTest(LtsTestCase):
    def test_monorepo_detects_runtime_commits_and_ignores_bookkeeping_and_docs(self):
        with tempfile.TemporaryDirectory() as root:
            origin = new_origin(root, 'libs')
            commit(origin, {
                'core-a/pom.xml': pom('core-a-parent', '1.0.3'),
                'core-b/pom.xml': pom('core-b', '2.0.0'),
            }, message='[maven-release-plugin] prepare release core-a-parent-1.0.3')
            git(origin, 'tag', 'core-a-parent-1.0.3')
            git(origin, 'tag', 'core-b-2.0.0')
            commit(origin, {
                'core-a/pom.xml': pom('core-a-parent', '1.0.4-SNAPSHOT'),
                'core-b/pom.xml': pom('core-b', '2.0.1-SNAPSHOT'),
            }, message='[maven-release-plugin] prepare for next development iteration')
            commit(origin, {
                'core-a/pom.xml': pom('core-a-parent', '1.0.4-SNAPSHOT', body='<!-- snapshot -->'),
            }, message='switch inter-module deps to SNAPSHOT after release')
            git(origin, 'branch', 'lts/26.4')
            commit(origin, {'core-a/README.md': 'docs\n'}, message='docs: update readme')
            commit(origin, {'.github/workflows/ci.yaml': 'name: ci\n'}, message='chore(deps): update actions')
            commit(origin, {'core-a/src/Main.java': 'class Main {}\n'}, message='fix: bug in core-a')

            repo = clone(origin, root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                data = lts._collect_java_from_clones('Java Libs', ['Netcracker/libs'], [('Netcracker/libs', repo)])

        self.assertEqual({}, data['unreleased']['lts/26.4'])
        self.assertNotIn('core-b', data['main_unreleased'])
        self.assertEqual(1, data['main_unreleased']['core-a']['count'])
        self.assertIn('fix: bug in core-a', data['main_unreleased']['core-a']['tooltip'])
        self.assertNotIn('docs: update readme', data['main_unreleased']['core-a']['tooltip'])
        self.assertTrue(
            data['main_unreleased']['core-a']['compare_url'].startswith('https://github.com/Netcracker/libs/commit/'),
            data['main_unreleased']['core-a']['compare_url'],
        )

    def test_single_product_java_service_detects_unreleased_commits_after_tag(self):
        with tempfile.TemporaryDirectory() as root:
            origin = new_origin(root, 'svc')
            commit(origin, {'pom.xml': pom('svc', '4.2.8')}, message='[maven-release-plugin] prepare release 4.2.8')
            git(origin, 'tag', '4.2.8')
            commit(origin, {'pom.xml': pom('svc', '4.2.9-SNAPSHOT')},
                   message='[maven-release-plugin] prepare for next development iteration')
            git(origin, 'branch', 'lts/26.4')
            commit(origin, {'src/App.java': 'class App {}\n'}, message='fix: handle null')

            repo = clone(origin, root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                data = lts._collect_java_from_clones('Java Services', ['Netcracker/svc'], [('Netcracker/svc', repo)])

        self.assertEqual({}, data['unreleased']['lts/26.4'])
        self.assertEqual(1, data['main_unreleased']['svc']['count'])
        self.assertIn('fix: handle null', data['main_unreleased']['svc']['tooltip'])
        self.assertEqual('https://github.com/Netcracker/svc/compare/4.2.8...main',
                         data['main_unreleased']['svc']['compare_url'])

    def test_commit_touching_both_docs_and_source_is_counted_as_unreleased(self):
        with tempfile.TemporaryDirectory() as root:
            origin = new_origin(root, 'svc')
            commit(origin, {'pom.xml': pom('svc', '1.0.0')}, message='[maven-release-plugin] prepare release 1.0.0')
            git(origin, 'tag', '1.0.0')
            commit(origin, {'pom.xml': pom('svc', '1.0.1-SNAPSHOT')},
                   message='[maven-release-plugin] prepare for next development iteration')
            git(origin, 'branch', 'lts/26.4')
            commit(origin, {'README.md': 'updated\n', 'src/App.java': 'class App {}\n'},
                   message='fix: update behavior and docs')

            repo = clone(origin, root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                data = lts._collect_java_from_clones('Java Services', ['Netcracker/svc'], [('Netcracker/svc', repo)])

        self.assertEqual(1, data['main_unreleased']['svc']['count'])
        self.assertIn('fix: update behavior and docs', data['main_unreleased']['svc']['tooltip'])

    def test_java_falls_back_to_prepare_release_commit_and_artifact_id_tag_and_skips_versionless(self):
        with tempfile.TemporaryDirectory() as root:
            # 1) Untagged monorepo module falls back to prepare-release commit; non-SNAPSHOT version is skipped.
            mono = new_origin(root, 'mono')
            commit(mono, {
                'core-a/pom.xml': pom('core-a-renamed', '1.0.3'),
                'core-b/pom.xml': pom('core-b', '2.0.0'),
            }, message='[maven-release-plugin] prepare release core-a-old-1.0.3')
            commit(mono, {
                'core-a/pom.xml': pom('core-a-renamed', '1.0.4-SNAPSHOT'),
            }, message='[maven-release-plugin] prepare for next development iteration')
            commit(mono, {
                'core-a/src/A.java': 'class A {}\n',
                'core-b/src/B.java': 'class B {}\n',
            }, message='fix: after untagged release')
            git(mono, 'branch', 'lts/26.4')

            # 2) Single-product service with artifactId-prefixed tag (no bare semver tag).
            svc = new_origin(root, 'svc')
            commit(svc, {'pom.xml': pom('my-svc', '3.1.0')},
                   message='[maven-release-plugin] prepare release my-svc-3.1.0')
            git(svc, 'tag', 'my-svc-3.1.0')
            commit(svc, {'pom.xml': pom('my-svc', '3.1.1-SNAPSHOT')},
                   message='[maven-release-plugin] prepare for next development iteration')
            commit(svc, {'src/Svc.java': 'class Svc {}\n'}, message='fix: service bug')
            git(svc, 'branch', 'lts/26.4')

            mono_repo = clone(mono, root)
            svc_repo = clone(svc, root)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                mono_data = lts._collect_java_from_clones('Java Libs', ['Netcracker/mono'],
                                                          [('Netcracker/mono', mono_repo)])
                svc_data = lts._collect_java_from_clones('Java Services', ['Netcracker/svc'],
                                                         [('Netcracker/svc', svc_repo)])

        self.assertEqual(1, mono_data['unreleased']['lts/26.4']['core-a']['count'])
        self.assertIn('fix: after untagged release', mono_data['unreleased']['lts/26.4']['core-a']['tooltip'])
        self.assertNotIn('core-b', mono_data['unreleased']['lts/26.4'])

        self.assertEqual(1, svc_data['unreleased']['lts/26.4']['svc']['count'])
        self.assertEqual('https://github.com/Netcracker/svc/compare/my-svc-3.1.0...lts/26.4',
                         svc_data['unreleased']['lts/26.4']['svc']['compare_url'])


class GoUnreleasedTest(unittest.TestCase):
    def setUp(self):
        lts._errors.clear()

    def test_go_unreleased_scopes_to_module_subdir_and_ignores_ci_commits(self):
        with tempfile.TemporaryDirectory() as root:
            origin = new_origin(root, 'go-svc')
            commit(origin, {
                'go.mod': 'module github.com/netcracker/go-svc\n',
                'sub/go.mod': 'module github.com/netcracker/go-svc/sub\n',
            }, message='init')
            git(origin, 'tag', 'v2.1.0')
            git(origin, 'tag', 'sub/v2.1.0')
            git(origin, 'checkout', '-q', '-b', 'lts/26.4')
            commit(origin, {'.github/workflows/ci.yaml': 'name: ci\n'}, message='chore(deps): update actions')
            commit(origin, {'sub/main.go': 'package main\n'}, message='fix: sub bug')
            git(origin, 'checkout', '-q', 'main')
            commit(origin, {'main.go': 'package main\n'}, message='fix: root bug')

            with tempfile.TemporaryDirectory() as tmpdir, \
                    mock.patch.object(lts, '_clone_repo', side_effect=lambda org_repo, token, d: clone(origin, d)):
                entries = lts._collect_one_go_repo('Go Services', 'Netcracker/go-svc', '', tmpdir)

        by_mod = {mod: (b_unrel, m_unrel) for mod, _, _, b_unrel, m_unrel in entries}
        root_lts, root_main = by_mod['github.com/netcracker/go-svc']
        sub_lts, sub_main = by_mod['github.com/netcracker/go-svc/sub']

        self.assertEqual({}, root_lts)
        self.assertEqual(1, root_main['count'])
        self.assertIn('fix: root bug', root_main['tooltip'])
        self.assertEqual('https://github.com/Netcracker/go-svc/compare/v2.1.0...main', root_main['compare_url'])

        self.assertEqual(1, sub_lts['lts/26.4']['count'])
        self.assertIn('fix: sub bug', sub_lts['lts/26.4']['tooltip'])
        self.assertTrue(
            sub_lts['lts/26.4']['compare_url'].startswith('https://github.com/Netcracker/go-svc/commit/'),
            sub_lts['lts/26.4']['compare_url'],
        )
        self.assertIsNone(sub_main)


if __name__ == '__main__':
    unittest.main()
