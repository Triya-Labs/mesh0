"""Shrink lane 2D screenshots before committing (2/3 scale, 96-colour palette PNG): ~24 MB -> ~7 MB.
The pixel checks run on the full-size screenshots during the test, so this only affects the stored evidence.
Usage: python3 tests/agentic/suites/ui/shrink_evidence.py"""
import os
from PIL import Image

D = os.path.join(os.path.dirname(__file__), '../../../../docs/qa-audit/evidence/ui')
for f in sorted(os.listdir(D)):
    if f.endswith('.png'):
        p = os.path.join(D, f)
        im = Image.open(p).convert('RGB')
        if im.width > 1000:
            im = im.resize((im.width * 2 // 3, im.height * 2 // 3), Image.LANCZOS)
        im.quantize(colors=96, method=Image.Quantize.MEDIANCUT).save(p, optimize=True)
