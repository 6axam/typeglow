"""Small configuration loader usable without starting the accessibility stack."""
import json
import math
import os
from pathlib import Path
import re


def config():
    path = Path(os.environ.get('TYPEGLOW_CONFIG', Path(__file__).with_name('config.json')))
    c = json.loads(path.read_text())
    for key, low, high in [('duration', 100, 5000), ('intensity', 0, 1),
                           ('radius', 1, 64), ('max_glows', 1, 256), ('settle_ms', 1, 100)]:
        n = c[key]
        if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or not low <= n <= high:
            raise ValueError('invalid-config')
    if not re.fullmatch('#[0-9a-fA-F]{6}', c['color']):
        raise ValueError('invalid-color')
    if not isinstance(c['include_classes'], list) or not all(isinstance(s, str) for s in c['include_classes']):
        raise ValueError('invalid-classes')
    for key in ['duration', 'max_glows', 'settle_ms']:
        c[key] = int(c[key])
    return c
