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
        self.assertEqual({lts.SPRING_FRAMEWORK: set()}, unknown)

    def test_a_declared_spring_framework_is_not_replaced(self):
        modules = {'a': {'frameworks': {lts.SPRING_BOOT: {'4.1.2'}, lts.SPRING_FRAMEWORK: {'7.0.6'}}}}
        frameworks, _ = lts.with_derived_spring_framework('Java Libs', modules)
        self.assertEqual({'7.0.6'}, frameworks['a'][lts.SPRING_FRAMEWORK])

    def test_a_failed_lookup_marks_only_its_module_unknown(self):
        modules = {'known': {'frameworks': {lts.SPRING_FRAMEWORK: {'7.0.9'}}},
                   'derived': {'frameworks': {lts.SPRING_BOOT: {'4.1.2'}}},
                   'failed': {'frameworks': {lts.SPRING_BOOT: {'9.9.9'}}}}
        frameworks, unknown = lts.with_derived_spring_framework('Java Libs', modules)
        self.assertEqual({'7.0.9'}, frameworks['known'][lts.SPRING_FRAMEWORK])
        self.assertEqual({'7.0.10'}, frameworks['derived'][lts.SPRING_FRAMEWORK])
        self.assertNotIn(lts.SPRING_FRAMEWORK, frameworks['failed'])
        self.assertEqual({lts.SPRING_FRAMEWORK: {'failed'}}, unknown)


class SummarizeFrameworksTest(unittest.TestCase):
    def test_one_version_across_modules_is_not_a_conflict(self):
        summary = lts.summarize_frameworks({'a': {lts.QUARKUS: {'3.33.5'}}, 'b': {lts.QUARKUS: {'3.33.5'}}}, {})
        self.assertEqual({'version': '3.33.5', 'conflict': False, 'incomplete': False, 'tooltip': '3.33.5: a, b'},
                         summary[lts.QUARKUS])

    def test_different_versions_are_a_conflict_listed_highest_first(self):
        summary = lts.summarize_frameworks({'a': {lts.SPRING_BOOT: {'4.1.9'}}, 'b': {lts.SPRING_BOOT: {'4.1.10'}}}, {})
        self.assertEqual({'version': '4.1.10', 'conflict': True, 'incomplete': False,
                          'tooltip': '4.1.10: b\n4.1.9: a'}, summary[lts.SPRING_BOOT])

    def test_unknown_modules_make_the_cell_incomplete(self):
        summary = lts.summarize_frameworks({'a': {lts.SPRING_FRAMEWORK: {'7.0.10'}}, 'b': {}},
                                           {lts.SPRING_FRAMEWORK: {'b'}})
        self.assertEqual({'version': '7.0.10', 'conflict': False, 'incomplete': True,
                          'tooltip': '7.0.10: a\nunknown: b'}, summary[lts.SPRING_FRAMEWORK])

    def test_differing_known_versions_conflict_even_when_some_are_unknown(self):
        summary = lts.summarize_frameworks({'a': {lts.SPRING_FRAMEWORK: {'7.0.10'}}, 'b': {lts.SPRING_FRAMEWORK: {'7.0.9'}},
                                            'c': {}}, {lts.SPRING_FRAMEWORK: {'c'}})
        self.assertEqual({'version': '7.0.10', 'conflict': True, 'incomplete': True,
                          'tooltip': '7.0.10: a\n7.0.9: b\nunknown: c'}, summary[lts.SPRING_FRAMEWORK])

    def test_a_cell_with_only_unknown_modules_has_no_version(self):
        summary = lts.summarize_frameworks({'b': {}}, {lts.SPRING_FRAMEWORK: {'b'}})
        self.assertEqual({'version': None, 'conflict': False, 'incomplete': True, 'tooltip': 'unknown: b'},
                         summary[lts.SPRING_FRAMEWORK])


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
        self.assertEqual({'version': '6.2.15', 'conflict': False, 'incomplete': False, 'tooltip': '6.2.15: core-a'},
                         frameworks[lts.SPRING_FRAMEWORK])

    def test_modules_of_a_set_of_libraries_with_different_versions_conflict_on_main(self):
        frameworks = self.data['main_frameworks']
        self.assertEqual({'version': '4.1.2', 'conflict': True, 'incomplete': False,
                          'tooltip': '4.1.2: core-a\n4.1.1: core-b'}, frameworks[lts.SPRING_BOOT])
        self.assertEqual({'version': '7.0.10', 'conflict': True, 'incomplete': False,
                          'tooltip': '7.0.10: core-a\n7.0.9: core-b'}, frameworks[lts.SPRING_FRAMEWORK])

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
        self.assertEqual([('github.com/netcracker/lib/v2', {'lts/1.0': 'v2.3.1'}, None),
                          ('github.com/netcracker/lib/v3', {}, lts.NOT_PUBLISHED)], modules)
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
    def test_highlighted_framework_cells_carry_the_tooltip(self):
        java = {
            'branches': ['lts/26.4'], 'modules': [], 'artifacts': {}, 'versions': {}, 'main_versions': {},
            'branch_artifacts': {}, 'main_artifacts': {}, 'export_prefix': 'java_libs_',
            'framework_rows': [lts.SPRING_FRAMEWORK],
            'frameworks': {'lts/26.4': {
                lts.SPRING_FRAMEWORK: {'version': None, 'conflict': False, 'incomplete': True,
                                       'tooltip': 'unknown: a'},
            }},
            'main_frameworks': {
                lts.SPRING_FRAMEWORK: {'version': '7.0.10', 'conflict': True, 'incomplete': True,
                                       'tooltip': '7.0.10: a\n7.0.9: b\nunknown: c'},
            },
        }
        with tempfile.TemporaryDirectory() as out:
            output = Path(out) / 'index.html'
            lts.generate_html(java, None, None, None, output)
            html = output.read_text(encoding='utf-8')
        self.assertIn('<td class="ver incomplete" title="unknown: a"><span>?</span></td>', html)
        self.assertIn('<td class="ver conflict" title="7.0.10: a\n7.0.9: b\nunknown: c"><span>7.0.10</span></td>',
                      html)


if __name__ == '__main__':
    unittest.main()
