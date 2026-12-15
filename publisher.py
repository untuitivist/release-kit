"""Two-phase publication: verify immutable assets before advertising a channel."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from distribution import custom, digest, fetch, filename, read_manifest, sign, validate, version


class Local:
    def __init__(self, settings, base):
        self.root = base / settings['path']

    def put(self, path, key):
        dest = self.root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        if '/' in key and dest.exists():
            if digest(dest) != digest(path):
                raise ValueError('Immutable object differs: ' + key)
            return
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            with path.open('rb') as stream:
                shutil.copyfileobj(stream, tmp)
        Path(tmp.name).replace(dest)
        if digest(dest) != digest(path):
            raise ValueError('Local copy failed')

    def stage(self, tag, files):
        for path in files:
            self.put(path, 'releases/{}/{}'.format(tag, path.name))

    def promote(self, tag, manifest):
        self.put(manifest, manifest.name)


class Bucket(Local):
    def __init__(self, settings, base):
        import boto3
        self.bucket = settings['bucket']
        self.prefix = settings.get('prefix', '').strip('/')
        session = boto3.Session(profile_name=settings.get('profile'))
        region = settings.get('region', 'auto' if settings['type'] == 'r2' else None)
        self.client = session.client('s3', endpoint_url=settings.get('endpoint'), region_name=region)

    def put(self, path, key):
        immutable = '/' in key
        cache = 'public,max-age=31536000,immutable' if immutable else 'no-cache'
        args = dict(Bucket=self.bucket, Key='/'.join(filter(None, [self.prefix, key])))
        with path.open('rb') as body:
            try:
                self.client.put_object(**args, Body=body, CacheControl=cache,
                                       **({'IfNoneMatch': '*'} if immutable else {}))
            except self.client.exceptions.ClientError as exc:
                if not immutable or exc.response['ResponseMetadata']['HTTPStatusCode'] != 412:
                    raise
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / 'verify'
            self.client.download_file(self.bucket, args['Key'], str(copy))
            if digest(copy) != digest(path):
                raise ValueError('Remote object differs: ' + key)


class GitHub:
    def __init__(self, settings, base):
        self.cfg = settings

    def gh(self, *args):
        env = os.environ.copy()
        if self.cfg.get('token_env'):
            env['GH_TOKEN'] = env[self.cfg['token_env']]
        return subprocess.check_output(['gh', 'release', *args, '-R', self.cfg['repository']],
                                       env=env, encoding='utf-8', stdin=subprocess.DEVNULL, timeout=600)

    def view(self, tag):
        return json.loads(self.gh('view', tag, '--json', 'assets,isDraft'))

    def stage(self, tag, files):
        try:
            release = self.view(tag)
        except subprocess.CalledProcessError:
            self.gh('create', tag, '--draft', '--title', tag, '--notes', self.cfg.get('notes', tag),
                    '--target', self.cfg.get('target', 'main'))
            release = self.view(tag)
        existing = {a['name'] for a in release['assets']}
        for path in files:
            if path.name not in existing:
                if not release['isDraft']:
                    raise ValueError('Published version is missing ' + path.name)
                self.gh('upload', tag, str(path))
        remote = {a['name']: a.get('digest') for a in self.view(tag)['assets']}
        for path in files:
            if remote.get(path.name) != 'sha256:' + digest(path):
                raise ValueError('GitHub digest mismatch: ' + path.name)

    def promote(self, tag, manifest):
        if self.view(tag)['isDraft']:
            self.gh('edit', tag, '--draft=false', '--latest')


def publish(config, args):
    config = Path(config).resolve()
    base = config.parent
    cfg = json.loads(config.read_text(encoding='utf-8-sig'))
    channel = filename(cfg.get('channel', 'stable'))
    if args.version:
        version(args.version)
    report = base / ('.release-{}-{}.json'.format(filename(cfg['app']), channel))
    previous = json.loads(report.read_text()) if args.retry_failed else None
    selected = args.target or ([k for k, v in previous['targets'].items() if v != 'published'] if previous else [])
    targets = {t['name']: t for t in cfg['publishers'] if not selected or t['name'] in selected}
    if len({t['name'] for t in cfg['publishers']}) != len(cfg['publishers']):
        raise ValueError('Publisher names must be unique')
    if previous and not selected:
        return previous
    if not targets or set(selected) - targets.keys():
        raise ValueError('Unknown or missing target')
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        if args.action == 'sync':
            source = next((s for s in cfg['sources'] if s['name'] == args.origin), None)
            if not source:
                raise ValueError('Select a source with --from')
            data = read_manifest(source, cfg, base, args.version or (previous or {}).get('version'))
            for name, meta in data['artifacts'].items():
                fetch(source, base, data['version'], name, folder / name)
                if digest(folder / name) != meta['sha256']:
                    raise ValueError('Source digest mismatch')
        else:
            tag = args.version or (previous or {}).get('version') or cfg['version']
            version(tag)
            data = dict(schema=1, app=cfg['app'], version=tag, channel=channel,
                        notes=cfg.get('notes', ''), artifacts={})
            for entry in cfg['artifacts']:
                path = base / entry
                output = folder / filename(path.name)
                if output.exists():
                    raise ValueError('Duplicate artifact name')
                shutil.copyfile(path, output)
                data['artifacts'][path.name] = dict(size=output.stat().st_size, sha256=digest(output))
            if cfg.get('signing_key_env'):
                data['signature'] = sign(data, os.environ[cfg['signing_key_env']])
        validate(data, cfg)
        tag = data['version']
        manifest = folder / (channel + '.json')
        manifest.write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')
        if previous and previous['digest'] != digest(manifest):
            raise ValueError('Retry requires identical release contents')
        files = list(folder.iterdir())
        adapters = {'github': GitHub, 'local': Local, 's3': Bucket, 'r2': Bucket}
        instances = {}
        results = dict(version=tag, digest=digest(manifest), targets={})
        status = results['targets']

        def execute(name, phase):
            target = targets[name]
            for attempt in range(cfg.get('retries', 0) + 1):
                try:
                    if phase == 'stage':
                        kind = target['type']
                        if kind == 'custom':
                            instance = custom(base, target, 'Publisher')
                        else:
                            instance = adapters[kind](target, base)
                        instances[name] = instance
                        instance.stage(tag, files)
                        return 'staged'
                    instances[name].promote(tag, manifest)
                    return 'published'
                except Exception as exc:
                    if attempt == cfg.get('retries', 0):
                        return 'failed: ' + str(exc)
                    time.sleep(1 + attempt)

        def record():
            tmp = report.with_suffix('.tmp')
            tmp.write_text(json.dumps(results, indent=2))
            tmp.replace(report)

        workers = min(8, len(targets)) if cfg.get('parallel', True) else 1
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for phase in ('stage', 'promote'):
                jobs = {pool.submit(execute, name, phase): name for name in targets
                        if phase == 'stage' or status[name] == 'staged'}
                for job in concurrent.futures.as_completed(jobs):
                    status[jobs[job]] = job.result()
                record()
                expected = 'staged' if phase == 'stage' else 'published'
                if any(status[n] != expected and t.get('required', True) for n, t in targets.items()):
                    raise RuntimeError(json.dumps(results))
        return results
