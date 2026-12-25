#!/usr/bin/env python3
"""Stage and publish signed BPlayer builds from this host."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from release_packages import verify_file
from release_publish import publish, recover, version_key
from release_runtime import Runtime, exclusive_lock, timestamp, write_json
from release_sources import clone, provenance, remote_snapshot

SOURCE = 'phoenixzqy/BPlayer'
SITE = 'phoenixzqy/phoenixzqy.github.io'
WORKFLOW = f'repos/{SOURCE}/actions/workflows/release.yml'
WORKFLOW_NAME = 'BPlayer Release Build'
RUNS = f'repos/{SOURCE}/actions/runs'
TITLE = 'BPlayer build '
PACKAGES = {
    'android': (
        ('android-selfsigned.apk', 'Android APK', 'universal', 'self-signed',
         'Installable development APK. Upgrades must use the same signing identity.'),
        ('android-selfsigned.aab', 'Android App Bundle', 'universal', 'self-signed',
         'Signed publishing bundle; not directly installable.'),
    ),
    'ios': (('ios-adhoc-signed.ipa', 'iOS application archive', 'arm64', 'ad-hoc',
             'Requires authorized signing and provisioning before installation on a device.'),),
    'macos': (('macos-adhoc-signed.zip', 'macOS application', 'universal', 'ad-hoc',
               'Ad-hoc signed; not notarized.'),),
    'windows': (('windows-x64-selfsigned.zip', 'Windows application', 'x64', 'self-signed',
                 'Extract the complete ZIP and keep all files together. Uses a development Authenticode signature.'),),
}
NON_APPLE_PACKAGES = {name: PACKAGES[name] for name in ('android', 'windows')}
NOTES = [
    'Development packages built from one BPlayer source revision.',
    'Android and Windows are self-signed; iOS and macOS are ad-hoc signed.',
]
MANIFEST = 'releases/bplayer/latest/manifest.json'


def read_record(path):
    return json.loads(path.read_text()) if path.exists() else {}


def directory_entries(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f'Expected a regular artifact directory: {path.name}')
    return {item.name: item for item in path.iterdir()}


def check_packages(root, packages=PACKAGES):
    """The successful native jobs verify signatures; verify the exact bytes again here."""
    groups = directory_entries(root)
    if groups.keys() != packages.keys():
        raise ValueError(f'Expected exactly these artifacts: {", ".join(packages)}')
    android_files = directory_entries(groups['android'])
    versions = [match[1] for name in android_files
                if (match := re.fullmatch(r'BPlayer-([0-9]+\.[0-9]+\.[0-9]+\+[0-9]+)-android-selfsigned\.apk', name))]
    if len(versions) != 1:
        raise ValueError('Expected one versioned Android APK')
    version, = versions
    if any(str(number) != part for number, part in zip(version_key(version), re.split(r'[.+]', version))):
        raise ValueError('Expected a canonical BPlayer version')
    prefix = f'BPlayer-{version}-'
    assets = []
    for platform, specs in packages.items():
        names = {prefix + spec[0] for spec in specs}
        sidecar = f'{prefix}{platform}.sha256' if platform != 'windows' else f'{next(iter(names))}.sha256'
        files = directory_entries(groups[platform])
        if files.keys() != names | {sidecar} or any(item.is_symlink() or not item.is_file() for item in files.values()):
            raise ValueError(f'Unexpected or missing files in the {platform} artifact')
        if files[sidecar].stat().st_size > 4096:
            raise ValueError(f'Oversized checksum sidecar for {platform}')
        checksums = {}
        for line in files[sidecar].read_text(encoding='ascii').splitlines():
            match = re.fullmatch(r'([a-f0-9]{64}) [ *](?:\./)?([^/\\]+)', line)
            if not match or match[2] not in names or match[2] in checksums:
                raise ValueError(f'Invalid checksum sidecar for {platform}')
            checksums[match[2]] = match[1]
        if checksums.keys() != names:
            raise ValueError(f'Missing checksum for {platform}')
        for suffix, label, arch, signing, notes in specs:
            name = prefix + suffix
            asset = {'name': label, 'platform': platform, 'architecture': arch, 'file': name,
                     'bytes': files[name].stat().st_size, 'sha256': checksums[name], 'signing': signing,
                     'installNotes': notes,
                     'url': f'https://github.com/{SITE}/releases/download/bplayer-v{version}/{name}'}
            verify_file(files[name], asset)
            assets.append(asset)
    return version, assets


def validated_run(runtime, record):
    run = runtime.api(f'{RUNS}/{record["run_id"]}')
    snapshot = record['snapshot']
    if (run['id'] != record['run_id'] or run['workflow_id'] != record['workflow_id'] or
            run['event'] != 'workflow_dispatch' or run['head_branch'] != snapshot['branch'] or
            run['head_repository']['full_name'] != SOURCE or run['display_title'] != TITLE + record['request_id'] or
            not re.fullmatch(r'[a-f0-9]{40}', run['head_sha'])):
        raise ValueError('Unexpected BPlayer workflow run identity')
    if run['head_sha'] != snapshot['commit']:
        raise ValueError('BPlayer main changed during dispatch; do not approve this run')
    return run


def wait_for(probe, seconds, message, interval=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(interval)
    raise RuntimeError(message)


def build(runtime, path, record, snapshot):
    if not record:
        workflow = runtime.api(WORKFLOW)
        if workflow['name'] != WORKFLOW_NAME or workflow['path'] != '.github/workflows/release.yml':
            raise ValueError('Build-only BPlayer workflow has not reached the default branch')
        if runtime.api(f'{WORKFLOW}/runs?status=in_progress&per_page=1')['workflow_runs'] or \
                runtime.api(f'{WORKFLOW}/runs?status=queued&per_page=1')['workflow_runs']:
            raise RuntimeError('A BPlayer release workflow is already running; wait for it to finish')
        record.update(snapshot=snapshot, workflow_id=workflow['id'], request_id=uuid.uuid4().hex, build_apple=False)
        write_json(path, record)
        runtime.run(['gh', 'api', '--method', 'POST', f'{WORKFLOW}/dispatches', '-f', f'ref={snapshot["branch"]}',
                     '-f', f'inputs[build_request_id]={record["request_id"]}', '-F', 'inputs[build_apple]=false'])

    if 'run_id' not in record:
        def find():
            runs = runtime.api(f'{WORKFLOW}/runs?event=workflow_dispatch&per_page=100')['workflow_runs']
            matches = [run['id'] for run in runs if run['display_title'] == TITLE + record['request_id']]
            if len(matches) > 1:
                raise ValueError('BPlayer dispatch identity is ambiguous')
            return matches[0] if matches else None

        record['run_id'] = wait_for(find, 120, 'Dispatch is unconfirmed; journal retained, not redispatching', 5)
        write_json(path, record)

    def completed():
        run = validated_run(runtime, record)
        return run if run['status'] == 'completed' else None

    run = wait_for(completed, runtime.timeout, 'BPlayer build is still active; rerun staging to resume')
    if run['conclusion'] != 'success':
        raise RuntimeError(f'BPlayer build {run["html_url"]} concluded {run["conclusion"]}; journal retained')
    return run


def download_build(runtime, record, run, destination):
    build_apple = record.get('build_apple', True)
    packages = PACKAGES if build_apple else NON_APPLE_PACKAGES
    response = runtime.api(f'{RUNS}/{run["id"]}/artifacts?per_page=100')
    artifacts = response['artifacts']
    attempt = runtime.api(f'{RUNS}/{run["id"]}/attempts/{run["run_attempt"]}')
    started = attempt['run_started_at']
    if (response['total_count'] != len(packages) or len(artifacts) != len(packages) or
            {item['name'] for item in artifacts} != packages.keys() or not started or
            any(item['expired'] or not item['created_at'] or item['created_at'] < started for item in artifacts)):
        raise ValueError('Missing, duplicate, stale or expired artifacts for this BPlayer build attempt')
    release_jobs = runtime.api(f'{RUNS}/{run["id"]}/attempts/{run["run_attempt"]}/jobs?per_page=100')['jobs']
    apple_result = 'success' if build_apple else 'skipped'
    expected = {'Prepare release': 'success', 'Build Android': 'success', 'Build Windows': 'success',
                'Build iOS': apple_result, 'Build macOS': apple_result}
    if len(release_jobs) != len(expected) or {job['name']: job['conclusion'] for job in release_jobs} != expected:
        raise ValueError('Unexpected BPlayer release jobs or conclusions')
    with tempfile.TemporaryDirectory(prefix='stage-', dir=destination.parent) as temporary:
        staged = Path(temporary) / 'build'
        archives = staged / 'artifacts'
        runtime.run(['gh', 'run', 'download', str(run['id']), '--repo', SOURCE, '--dir', archives])
        version, assets = check_packages(archives, packages)
        if validated_run(runtime, record)['run_attempt'] != run['run_attempt']:
            raise RuntimeError('BPlayer build was rerun during download; retry staging')
        write_json(staged / 'staged.json', {'run_id': run['id'], 'run_attempt': run['run_attempt'],
                                          'snapshot': record['snapshot'], 'version': version, 'assets': assets,
                                          'build_apple': build_apple})
        staged.replace(destination)


def stage(runtime, state, check):
    pending = state / 'bplayer-build.json'
    record = read_record(pending)
    if record.get('run_id'):
        staged_path = state / 'bplayer-builds' / str(record['run_id'])
        if (staged_path / 'staged.json').is_file() and not read_record(staged_path / 'publish.json').get('complete'):
            runtime.event(f'Using staged BPlayer build {record["run_id"]} in {staged_path}')
            return record['run_id']
        if read_record(staged_path / 'publish.json').get('complete'):
            record = {}
    if not record:
        snapshot = remote_snapshot(runtime, SOURCE)
        snapshot.update(dependencies={}, site_repository=SITE)
        content = runtime.api(f'repos/{SITE}/contents/{MANIFEST}')
        manifest = json.loads(base64.b64decode(content['content']))
        if manifest['release']:
            tag = 'bplayer-v' + manifest['release']['version']
            previous = runtime.api(f'repos/{SITE}/releases/tags/{tag}')
            if provenance(previous['body'])['commit'] == snapshot['commit']:
                runtime.event('No unpublished BPlayer updates')
                return
    else:
        snapshot = record['snapshot']
    if check:
        runtime.event('BPlayer build not staged yet; --stage builds or resumes staging without publishing')
        return
    run = build(runtime, pending, record, snapshot)
    destination = state / 'bplayer-builds' / str(run['id'])
    destination.parent.mkdir(mode=0o700, exist_ok=True)
    download_build(runtime, record, run, destination)
    runtime.event(f'Staged BPlayer build {run["id"]} in {destination}')
    return run['id']


def ensure_new_version(runtime, version):
    candidate = version_key(version)
    if candidate[3] < 1:
        raise ValueError('A BPlayer release requires a positive build number')
    for repository in (SITE, SOURCE):
        releases = runtime.pages(f'repos/{repository}/releases?per_page=100')
        tags = runtime.pages(f'repos/{repository}/tags?per_page=100')
        for tag in {release['tag_name'] for release in releases} | {item['name'] for item in tags}:
            if tag.startswith('bplayer-v'):
                existing = version_key(tag.removeprefix('bplayer-v'))
                if candidate[:3] <= existing[:3] or candidate[3] <= existing[3]:
                    raise ValueError(f'BPlayer version {version} is not newer than {tag}; stage a new build')


def publish_build(runtime, args, root, run_id):
    from release_apps import configure_site

    staged = args.state_dir / 'bplayer-builds' / str(run_id)
    record = read_record(staged / 'staged.json')
    if not record or record['run_id'] != run_id or record['snapshot']['repository'] != SOURCE:
        raise ValueError('Select a locally staged BPlayer build by its run ID')
    journal_path = staged / 'publish.json'
    journal = read_record(journal_path)
    if journal.get('complete'):
        runtime.event('This BPlayer build has already been published')
        return
    build_apple = record.get('build_apple', True)
    version, assets = check_packages(staged / 'artifacts', PACKAGES if build_apple else NON_APPLE_PACKAGES)
    if version != record['version'] or assets != record['assets']:
        raise ValueError('Staged packages no longer match the verified build')
    snapshot = remote_snapshot(runtime, SITE)
    runtime.site_branch = snapshot['branch']
    site = clone(runtime, snapshot, args.workspace, root)
    current = json.loads((site / MANIFEST).read_text())['release']
    if current and (version_key(version) < version_key(current['version']) or
                    (version == current['version'] and not journal.get('create_intent'))):
        raise ValueError('BPlayer version already published or superseded; do not overwrite it')
    tag = f'bplayer-v{version}'
    if not journal.get('create_intent'):
        ensure_new_version(runtime, version)
        notes = NOTES if build_apple else [NOTES[0], 'Android and Windows are self-signed. No iOS or macOS builds in this release.']
        data = {'schemaVersion': 1, 'appId': 'bplayer', 'release': {
            'version': version, 'channel': 'preview', 'publishedAt': timestamp(), 'notes': notes, 'assets': assets}}
        journal = {'app': 'bplayer', 'tag': tag, 'snapshot': record['snapshot'], 'manifest': data,
                   'build_run': run_id, 'build_attempt': record['run_attempt']}
        write_json(journal_path, journal)
    configure_site(runtime, site)
    output = root / 'packages'

    def copy_packages():
        output.mkdir(exist_ok=True)
        for asset in assets:
            name = asset['file']
            shutil.copyfile(staged / 'artifacts' / asset['platform'] / name, output / name)

    if journal.get('create_intent'):
        if journal['manifest']['release']['assets'] != assets or journal['build_run'] != run_id:
            raise ValueError('Interrupted publication does not match the selected build')
        recover(runtime, site, journal_path, journal, output, rebuild=copy_packages)
    else:
        copy_packages()
        publish(runtime, record['snapshot'], journal['manifest'], output, site, journal_path, journal)
    if not journal.get('superseded'):
        runtime.event(f'BPlayer {version} is available on the Apps page')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='Detect an update without dispatching')
    mode.add_argument('--stage', action='store_true', help='Build and stage packages locally; never publish')
    mode.add_argument('--release', action='store_true', help='Stage a build and publish it, or resume a pending release')
    mode.add_argument('--publish', type=int, metavar='RUN_ID', help='Publish a specific staged build without dispatching')
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.local/state/app-release')
    parser.add_argument('--workspace', type=Path, default=Path.home() / 'workspace')
    parser.add_argument('--timeout', type=int, default=7200)
    args = parser.parse_args(argv)
    if args.timeout <= 0 or (args.publish is not None and args.publish <= 0):
        parser.error('Timeout and run ID must be positive')
    args.state_dir = args.state_dir.expanduser().resolve()
    args.workspace = args.workspace.expanduser().resolve()
    runtime = Runtime(args.state_dir / 'runs' / ('bplayer-' + uuid.uuid4().hex[:12]), args.timeout)
    runtime.site_repository = SITE

    def interrupt(_signal, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        with exclusive_lock(args.state_dir / 'release.lock'):
            run_id = args.publish if args.publish else stage(runtime, args.state_dir, args.check)
            if run_id is not None and (args.release or args.publish):
                with tempfile.TemporaryDirectory(prefix='bplayer-publish-') as temporary:
                    publish_build(runtime, args, Path(temporary), run_id)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.TimeoutExpired,
            zipfile.BadZipFile, KeyboardInterrupt) as error:
        runtime.event(f'FAILED: {error}; logs: {runtime.directory}')
        return 130 if isinstance(error, KeyboardInterrupt) else 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    sys.exit(main())
