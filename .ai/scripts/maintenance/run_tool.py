"""Developer CLI launcher. Running without a tool only lists available names."""
from pathlib import Path
import runpy
import sys

folder = Path(__file__).resolve().parent
root = folder.parents[2]
sys.path[:0] = [str(root), str(folder.parent)]
available = sorted(p.stem for p in folder.glob('*.py')
                   if p.stem not in {'__init__', 'run_tool'})
if len(sys.argv) < 2 or sys.argv[1] not in available:
    print('Usage: python .ai/scripts/maintenance/run_tool.py <tool> [arguments]')
    print('Tools: ' + ', '.join(available))
    raise SystemExit(0 if len(sys.argv) < 2 else 2)
tool = sys.argv.pop(1)
runpy.run_module('maintenance.' + tool, run_name='__main__')
