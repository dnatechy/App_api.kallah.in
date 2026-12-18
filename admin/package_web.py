"""Package one compiled environment and console. Does not publish or touch the live web root."""
import argparse
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

parser = argparse.ArgumentParser()
parser.add_argument("env", choices=("dev","tst","prd"))
parser.add_argument("build", type=Path)
parser.add_argument("output", type=Path)
args = parser.parse_args()
site = Path(__file__).parent / "sync" / "ui"
if f'<base href="/{args.env}/">' not in (args.build/"index.html").read_text(encoding="utf8"):
    parser.error("Build base must match environment")
if not (args.build/"main.dart.js").is_file() or (args.build/"sync").exists():
    parser.error("Expected a clean Flutter web build")
with ZipFile(args.output,"x",compression=ZIP_DEFLATED) as z:
    for p in sorted(args.build.rglob("*")):
        if p.is_file() and not p.name.startswith("."):
            z.write(p, args.env+"/"+p.relative_to(args.build).as_posix())
    for name in ("index.html","sync.js","style.css",".htaccess"):
        z.write(site/name, args.env+"/sync/"+name)
with ZipFile(args.output) as z:
    if z.testzip() or any(not p.startswith(args.env+"/") for p in z.namelist()):
        raise SystemExit("Invalid archive")
    print("ADMIN_WEB_PACKAGE_OK",args.env,len(z.namelist()))
