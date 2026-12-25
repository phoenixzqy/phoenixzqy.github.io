"""Verify BPlayer's local handoff and prevent unintended publication."""
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

import release_bplayer as bplayer
import scheduled_release
from release_runtime import write_json

VERSION = '0.7.15+22'
STARTED = '2026-12-13T08:00:00Z'


class BPlayerHandoffTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = {'run_id': 99, 'request_id': 'test', 'workflow_id': 4, 'snapshot': {
            'repository': bplayer.SOURCE, 'branch': 'main', 'commit': 'b' * 40, 'dependencies': {}}}
        self.run = {'id': 99, 'workflow_id': 4, 'event': 'workflow_dispatch', 'head_branch': 'main',
                    'head_repository': {'full_name': bplayer.SOURCE}, 'display_title': bplayer.TITLE + 'test',
                    'head_sha': 'b' * 40, 'status': 'completed', 'conclusion': 'success', 'run_attempt': 1,
                    'html_url': 'https://github.com/phoenixzqy/BPlayer/actions/runs/99'}

    def write_packages(self, root, packages=bplayer.PACKAGES):
        for platform, specs in packages.items():
            folder = root / platform
            folder.mkdir(parents=True)
            lines = []
            for suffix, *_ in specs:
                file = folder / f'BPlayer-{VERSION}-{suffix}'
                with zipfile.ZipFile(file, 'w') as archive:
                    archive.writestr('package', 'approved bytes')
                entry = './' + file.name if platform != 'windows' else file.name
                lines.append(f'{hashlib.sha256(file.read_bytes()).hexdigest()}  {entry}\n')
            name = file.name if platform == 'windows' else f'BPlayer-{VERSION}-{platform}'
            (folder / f'{name}.sha256').write_text(''.join(lines), encoding='ascii')

    def test_packages_must_share_one_version_and_match_checksums(self):
        self.write_packages(self.root)
        version, assets = bplayer.check_packages(self.root)
        self.assertEqual(version, VERSION)
        self.assertEqual([asset['platform'] for asset in assets], ['android', 'android', 'ios', 'macos', 'windows'])
        self.assertTrue(all(f'{bplayer.SITE}/releases/download/bplayer-v{VERSION}/' in asset['url'] for asset in assets))
        package = self.root / 'android' / assets[0]['file']
        package.write_bytes(package.read_bytes() + b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum/size mismatch'):
            bplayer.check_packages(self.root)

    def test_check_packages_rejects_unapproved_extra_files(self):
        self.write_packages(self.root)
        (self.root / 'android' / 'private.log').write_text('not a package')
        with self.assertRaisesRegex(ValueError, 'Unexpected or missing files'):
            bplayer.check_packages(self.root)

    def test_successful_staging_downloads_once_and_cannot_publish(self):
        runtime = Mock()
        runtime.timeout = 30
        artifacts = [{'name': platform, 'expired': False, 'created_at': STARTED} for platform in bplayer.PACKAGES]
        runtime.api.side_effect = [self.run, {'total_count': len(artifacts), 'artifacts': artifacts},
                                   {'run_started_at': STARTED}, {'jobs': [
                                       {'name': name, 'conclusion': 'success'} for name in (
                                           'Prepare release', 'Build Android', 'Build iOS', 'Build macOS', 'Build Windows')]},
                                   self.run]
        runtime.run.side_effect = lambda command: self.write_packages(Path(command[-1]))
        write_json(self.root / 'bplayer-build.json', self.record)
        with patch.object(bplayer, 'publish') as uploader:
            self.assertEqual(bplayer.stage(runtime, self.root, False), 99)
            self.assertEqual(bplayer.stage(runtime, self.root, False), 99)
        uploader.assert_not_called()
        command, = runtime.run.call_args.args
        self.assertEqual(command[:4], ['gh', 'run', 'download', '99'])
        runtime.run.assert_called_once()
        staged = self.root / 'bplayer-builds/99/staged.json'
        self.assertEqual(bplayer.read_record(staged)['version'], VERSION)

    def test_dispatch_excludes_apple_and_records_matrix_before_waiting(self):
        runtime = Mock()
        runtime.api.side_effect = [{'name': bplayer.WORKFLOW_NAME, 'path': '.github/workflows/release.yml', 'id': 4},
                                   {'workflow_runs': []}, {'workflow_runs': []}]
        pending = self.root / 'bplayer-build.json'
        with patch.object(bplayer, 'wait_for', side_effect=[99, self.run]):
            bplayer.build(runtime, pending, {}, self.record['snapshot'])
        self.assertIn('inputs[build_apple]=false', runtime.run.call_args.args[0])
        self.assertIs(bplayer.read_record(pending)['build_apple'], False)

    def test_non_apple_build_requires_exact_jobs_and_packages(self):
        runtime = Mock()
        record = dict(self.record, build_apple=False)
        packages = {name: bplayer.PACKAGES[name] for name in ('android', 'windows')}
        artifacts = [{'name': name, 'expired': False, 'created_at': STARTED} for name in packages]
        jobs = [{'name': name, 'conclusion': 'success'} for name in ('Prepare release', 'Build Android', 'Build Windows')]
        jobs.extend({'name': name, 'conclusion': 'skipped'} for name in ('Build iOS', 'Build macOS'))
        responses = [{'total_count': 2, 'artifacts': artifacts}, {'run_started_at': STARTED}, {'jobs': jobs}]
        staged = self.root / 'staged'
        for job in jobs:
            original = job['conclusion']
            job['conclusion'] = 'failure'
            runtime.api.side_effect = responses
            with self.assertRaisesRegex(ValueError, 'jobs'):
                bplayer.download_build(runtime, record, self.run, staged)
            job['conclusion'] = original
        runtime.run.assert_not_called()
        runtime.api.side_effect = responses + [self.run]
        runtime.run.side_effect = lambda command: self.write_packages(Path(command[-1]), packages)
        bplayer.download_build(runtime, record, self.run, staged)
        saved = bplayer.read_record(staged / 'staged.json')
        self.assertIs(saved['build_apple'], False)
        self.assertEqual([asset['platform'] for asset in saved['assets']], ['android', 'android', 'windows'])

    def test_mixed_attempt_artifacts_do_not_download(self):
        runtime = Mock()
        artifacts = [{'name': name, 'expired': False, 'created_at': STARTED} for name in bplayer.PACKAGES]
        artifacts[0]['created_at'] = '2026-12-13T07:00:00Z'
        runtime.api.side_effect = [{'total_count': len(artifacts), 'artifacts': artifacts}, {'run_started_at': STARTED}]
        with self.assertRaisesRegex(ValueError, 'stale or expired'):
            bplayer.download_build(runtime, self.record, self.run, self.root / 'staged')
        runtime.run.assert_not_called()

    def test_successful_run_at_wrong_revision_is_not_approved(self):
        runtime = Mock()
        runtime.api.return_value = dict(self.run, head_sha='c' * 40)
        with self.assertRaisesRegex(ValueError, 'changed during dispatch'):
            bplayer.validated_run(runtime, self.record)

    def test_failed_workflow_stays_resumable_without_replacing_its_run(self):
        runtime = Mock()
        runtime.timeout = 30
        runtime.api.return_value = dict(self.run, conclusion='failure')
        path = self.root / 'bplayer-build.json'
        write_json(path, self.record)
        with self.assertRaisesRegex(RuntimeError, 'concluded failure'):
            bplayer.build(runtime, path, self.record, self.record['snapshot'])
        runtime.run.assert_not_called()
        self.assertEqual(bplayer.read_record(path)['run_id'], 99)

    def test_explicit_publish_uses_staged_run_and_shared_publisher(self):
        runtime = Mock()
        runtime.pages.return_value = []
        staged = self.root / 'bplayer-builds/99'
        self.write_packages(staged / 'artifacts')
        version, assets = bplayer.check_packages(staged / 'artifacts')
        write_json(staged / 'staged.json', dict(self.record, version=version, assets=assets, run_attempt=1))
        site = self.root / 'site'
        write_json(site / bplayer.MANIFEST, {'release': None})
        args = SimpleNamespace(state_dir=self.root, workspace=self.root)
        with patch.object(bplayer, 'remote_snapshot', return_value={'branch': 'main'}), \
                patch.object(bplayer, 'clone', return_value=site), patch('release_apps.configure_site'), \
                patch.object(bplayer, 'publish') as uploader:
            bplayer.publish_build(runtime, args, self.root, 99)
        uploader.assert_called_once()
        _, snapshot, data, output, _, _, journal = uploader.call_args.args
        self.assertEqual(snapshot, self.record['snapshot'])
        self.assertEqual(data['release']['assets'], assets)
        self.assertEqual(journal['build_run'], 99)
        self.assertEqual({item.name for item in output.iterdir()}, {asset['file'] for asset in assets})

    def test_legacy_release_or_tag_can_block_a_stale_build_number(self):
        runtime = Mock()
        runtime.pages.side_effect = [[], [], [{'tag_name': 'bplayer-v0.7.14+23'}], []]
        with self.assertRaisesRegex(ValueError, 'not newer'):
            bplayer.ensure_new_version(runtime, VERSION)

    def test_release_publishes_the_staged_run_without_manual_approval(self):
        with patch.object(bplayer, 'stage', return_value=99) as staging, \
                patch.object(bplayer, 'publish_build') as publisher:
            self.assertEqual(bplayer.main(['--release', '--state-dir', str(self.root)]), 0)
        staging.assert_called_once()
        publisher.assert_called_once()
        self.assertEqual(publisher.call_args.args[-1], 99)

    def test_release_without_updates_and_stage_only_do_not_publish(self):
        for mode, staged in (('--release', None), ('--stage', 99), ('--check', 99)):
            with self.subTest(mode=mode), patch.object(bplayer, 'stage', return_value=staged), \
                    patch.object(bplayer, 'publish_build') as publisher:
                self.assertEqual(bplayer.main([mode, '--state-dir', str(self.root)]), 0)
                publisher.assert_not_called()

    def test_scheduler_launches_automatic_release_but_check_is_read_only(self):
        (self.root / 'scripts/app-release').mkdir(parents=True)
        (self.root / 'scripts/app-release/release_bplayer.py').touch()
        args = SimpleNamespace(group='bplayer', tooling_dir=self.root, check=False, state_dir=self.root)
        with patch.object(scheduled_release, 'run') as command:
            scheduled_release.release_bplayer(args)
            argv, = command.call_args.args
            self.assertIn('--release', argv)
            args.check = True
            scheduled_release.release_bplayer(args)
        argv, = command.call_args.args
        self.assertIn('--check', argv)
        self.assertNotIn('--release', argv)
