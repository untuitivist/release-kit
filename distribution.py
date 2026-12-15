"""Shared release format and download adapters. Optional dependencies load on use."""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
from urllib.request import urlopen


def version(tag):
    if not re.fullmatch(r'v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', tag):
        raise ValueError('Expected a stable version like v1.2.3')
    return tuple(map(int, tag.lstrip('v').split('.')))


def filename(name):
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]*', name):
        raise ValueError('Invalid release filename: ' + name)
    return name


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(chunk)
    return checksum.hexdigest()


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':')).encode()


def sign(data, key):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    private = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key))
    return base64.b64encode(private.sign(canonical(data))).decode()


def validate(data, cfg):
    version(data['version'])
    if (data['schema'] != 1 or data['app'] != cfg['app'] or
            data['channel'] != cfg.get('channel', 'stable') or not data['artifacts']):
        raise ValueError('Release identity mismatch')
    for name, item in data['artifacts'].items():
        if not filename(name).endswith('.zip') or not re.fullmatch('[a-f0-9]{64}', item['sha256']):
            raise ValueError('Invalid artifact')
    if cfg.get('public_key'):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(cfg['public_key']))
        unsigned = dict(data)
        signature = unsigned.pop('signature', '')
        try:
            public.verify(base64.b64decode(signature), canonical(unsigned))
        except Exception as error:
            raise ValueError('Invalid manifest signature') from error


def custom(base, settings, role):
    spec = importlib.util.spec_from_file_location('release_extension', str(base / settings['module']))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, settings.get('class', role))(settings, base)


def fetch(source, base, tag, name, output):
    kind = source['type']
    if kind == 'custom':
        return custom(base, source, 'Provider').download(tag, name, output)
    if kind == 'github-private':
        args = ['gh', 'release', 'download']
        if tag:
            args.append(tag)
        subprocess.run(args + ['-R', source['repository'], '-p', name, '-O', str(output), '--clobber'],
                       check=True, timeout=300, stdin=subprocess.DEVNULL)
        return
    relative = 'releases/{}/{}'.format(tag, name) if tag else name
    if kind == 'local':
        shutil.copyfile(base / source['path'] / relative, output)
        return
    if kind == 'github':
        route = 'download/' + tag if tag else 'latest/download'
        url = 'https://github.com/{}/releases/{}/{}'.format(source['repository'], route, name)
    elif kind == 'http':
        url = source['url'].rstrip('/') + '/' + relative
    else:
        raise ValueError('Unknown provider: ' + kind)
    with urlopen(url, timeout=source.get('timeout', 30)) as response, output.open('wb') as dest:
        shutil.copyfileobj(response, dest)


def sources(cfg):
    items = sorted(cfg['sources'], key=lambda s: s.get('priority', 100))
    strategy = cfg.get('strategy', 'priority')
    if strategy == 'offline':
        return [s for s in items if s['type'] == 'local']
    if strategy == 'manual':
        return [s for s in items if s['name'] == cfg['source']]
    if strategy not in ('priority', 'fastest'):
        raise ValueError('Unknown strategy')
    return items


def read_manifest(source, cfg, base, tag=None):
    name = filename(cfg.get('channel', 'stable')) + '.json'
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / name
        fetch(source, base, tag, name, output)
        data = json.loads(output.read_text(encoding='utf-8'))
        validate(data, cfg)
        if tag and tag != data['version']:
            raise ValueError('Unexpected release version')
        return data


def check(cfg, base, current):
    import concurrent.futures
    machine = platform.machine().lower()
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64'}.get(machine, machine)
    asset = filename(cfg['asset'].format(os=platform.system().lower(), arch=arch))
    errors = []
    candidates = sources(cfg)

    def inspect(source):
        data = read_manifest(source, cfg, base)
        tag = data['version']
        return {'latest': tag, 'notes': data.get('notes', ''), 'source': source['name'],
                'available': not current or version(tag) > version(current),
                'asset': asset, 'sha256': data['artifacts'][asset]['sha256']}

    if cfg.get('strategy') == 'fastest':
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        try:
            jobs = [pool.submit(inspect, s) for s in candidates]
            for job in concurrent.futures.as_completed(jobs):
                try:
                    return job.result()
                except Exception as exc:
                    errors.append(str(exc))
        finally:
            pool.shutdown(wait=False)
    else:
        for source in candidates:
            try:
                return inspect(source)
            except Exception as exc:
                errors.append(str(exc))
    raise RuntimeError('No usable release: ' + ' / '.join(errors))


def download(cfg, base, info, output):
    errors = []
    for source in sorted(sources(cfg), key=lambda s: s['name'] != info['source']):
        try:
            fetch(source, base, info['latest'], info['asset'], output)
            if digest(output) != info['sha256']:
                raise ValueError('SHA-256 mismatch')
            return
        except Exception as exc:
            errors.append('{}: {}'.format(source['name'], exc))
    raise RuntimeError('Download failed: ' + ' / '.join(errors))
