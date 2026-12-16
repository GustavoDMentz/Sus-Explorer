"""Explicit terminology update; the application itself never downloads it.

    python refresh_terminology.py [--allow-shrink]

Downloads the official ValueSet (Ministério da Saúde) and CodeSystem (SES-GO), validates
them and replaces sus_explorer/terminology_snapshot.json atomically. A failure keeps the
previous snapshot. Review `git diff` before committing: the commit publishes it.
"""
import argparse
import json

from sus_explorer.terminology import terminology

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--allow-shrink", action="store_true",
                    help="aceitar perda de mais de 20% dos conceitos após revisão")
manifest = terminology.refresh(allow_shrink=parser.parse_args().allow_shrink)
print(json.dumps(manifest, ensure_ascii=False, indent=2))
