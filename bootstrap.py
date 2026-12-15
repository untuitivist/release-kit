"""Generate a standalone static-site deployment in the host repository."""
import argparse
import json
from pathlib import Path


def initialize(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('--repo')
    parser.add_argument('--app')
    parser.add_argument('--workflow', action='store_true')
    args = parser.parse_args(argv)
    repo = args.repo or input('GitHub release repository (owner/name): ').strip()
    app = args.app or repo.split('/')[-1]
    workflow = args.workflow or (not args.repo and input('Generate tag workflow? [y/N] ').lower() == 'y')
    kit = Path(__file__).resolve().parent
    client = json.loads((kit / 'example.json').read_text())
    client.pop('repository')
    source = dict(type='github', name='origin', repository=repo)
    client.update(app=app, sources=[source])
    for key in ('validate', 'activate', 'health', 'stop'):
        client[key][1] = 'release_host.py'
    publisher = dict(app=app, artifacts=['dist/app.zip'], publishers=[source], retries=2)
    outputs = {'release.client.json': json.dumps(client, indent=2),
               'release.publish.json': json.dumps(publisher, indent=2),
               'release_host.py': (kit / 'example.py').read_text(encoding='utf-8')}
    if workflow:
        outputs['.github/workflows/release.yml'] = (kit / 'examples/tag.yml').read_text(encoding='utf-8')
    for name in outputs:
        if Path(name).exists():
            raise FileExistsError(name)
    for name, text in outputs.items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(text + '\n', encoding='utf-8')
        print(name)
