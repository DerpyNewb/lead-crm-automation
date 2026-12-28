"""Put the demo page and the Python files it runs into output/site.

    python web/build.py          then: python -m http.server -d output/site 8792 --bind 127.0.0.1
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / 'output' / 'site'

shutil.copytree(ROOT / 'web', SITE, ignore=shutil.ignore_patterns('build.py', 'make_samples.py', '__pycache__'), dirs_exist_ok=True)
for name in ('engine.py', 'providers.py', 'fake_hubspot.py'):
    shutil.copy(ROOT / name, SITE)
print(f'Built {SITE}')
