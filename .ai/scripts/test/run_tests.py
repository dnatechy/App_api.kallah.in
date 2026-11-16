"""Run the existing disposable test suite from any working directory."""
from pathlib import Path
import os
import runpy
import sys

root = Path(__file__).resolve().parents[3]
os.chdir(root)
# Private policy fixtures must stay outside the application security root.
sys.path[:0] = [str(root), str(root / '.ai/scripts')]
sys.argv = ['unittest', 'discover', '-s', str(root / '.ai/tests'), *sys.argv[1:]]
runpy.run_module('unittest', run_name='__main__', alter_sys=True)
