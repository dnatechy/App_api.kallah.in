"""Offline DEV QR printer. Run on the private workstation with ReportLab installed."""
import csv
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel
from . import URL
from .model import code_of, display, check


def svg(code):
    target=URL+display(code)
    qr=QRCode(5,QRErrorCorrectLevel.Q)
    qr.addData(target)
    qr.make()
    n=qr.getModuleCount()+8
    cells=''.join(f'M{x+4} {y+4}h1v1h-1z' for y,r in enumerate(qr.modules) for x,b in enumerate(r) if b)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="900" height="900" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<title>DEV ONLY {target}</title><rect width="{n}" height="{n}" fill="white"/><path d="{cells}"/></svg>')


def print_batch(codes,path):
    seen=set()
    with ZipFile(path,'x',compression=ZIP_DEFLATED) as f:
        for raw in codes:
            code=code_of(raw)
            check(code and code not in seen,'DUPLICATE_CODE')
            seen.add(code)
            f.writestr('DEV-'+display(code)+'.svg',svg(code))


if __name__=='__main__':
    import sys
    with Path(sys.argv[1]).open() as data:
        print_batch([r['visiting_id'] for r in csv.DictReader(data)],sys.argv[2])

