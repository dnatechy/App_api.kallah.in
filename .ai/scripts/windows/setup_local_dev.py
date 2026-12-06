#!/usr/bin/env python3
"""Create only local VS Code config and a private debug TLS certificate."""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import ssl
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

ROOT = Path(__file__).resolve().parents[4]
TITLE = "KALLAH: Local DEV HTTPS (apienv)"


def read_json(path):
    if not path.exists():
        return {}
    # Do not silently rewrite an existing JSONC settings file with comments.
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Review non-object VS Code file: {path.name}")
    return value


def setup_vscode():
    folder = ROOT / ".vscode"
    folder.mkdir(exist_ok=True)
    settings_path, launch_path = folder / "settings.json", folder / "launch.json"
    settings, launch = read_json(settings_path), read_json(launch_path)
    settings.update({"python.defaultInterpreterPath": sys.executable,
                     "python.terminal.activateEnvironment": True})
    launch.setdefault("version", "0.2.0")
    configs = launch.setdefault("configurations", [])
    if not isinstance(configs, list):
        raise ValueError("Review existing launch.json configurations")
    configs[:] = [c for c in configs if not isinstance(c, dict) or c.get("name") != TITLE]
    configs.append({
        "name": TITLE, "type": "debugpy", "request": "launch",
        "python": sys.executable,
        "program": "\u0024{workspaceFolder}/dev/.ai/scripts/windows/local_dev.py",
        "cwd": "\u0024{workspaceFolder}/dev",
        "envFile": "\u0024{workspaceFolder}/.vscode/local-dev.empty.env",
        "console": "integratedTerminal", "justMyCode": True,
    })
    for path, data in ((settings_path, settings), (launch_path, launch)):
        path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")
    (folder / "local-dev.empty.env").touch(exist_ok=True)


def setup_tls(ips):
    folder = Path.home() / ".kallah-private" / "local-dev-tls"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    ca_path = folder / "ca.pem"
    cert_path = folder / "server.pem"
    key_path = folder / "server-key.pem"
    files = [ca_path, cert_path, key_path]
    if any(p.exists() for p in files):
        if not all(p.is_file() for p in files):
            raise RuntimeError("Incomplete TLS folder; review privately before creating new files")
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if (not set(ips).issubset(set(sans.get_values_for_type(x509.IPAddress)))
                or cert.not_valid_after_utc <= dt.datetime.now(dt.timezone.utc)
                or ca.not_valid_after_utc <= dt.datetime.now(dt.timezone.utc)):
            raise RuntimeError("TLS certificate expired or missing LAN IP; preserve old folder and create a new one explicitly")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert_path), str(key_path))
    else:
        now = dt.datetime.now(dt.timezone.utc)
        ca_key = ec.generate_private_key(ec.SECP256R1())
        leaf_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KALLAH Local DEV CA")])
        leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KALLAH Local DEV")])
        ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - dt.timedelta(minutes=5))
              .not_valid_after(now + dt.timedelta(days=365))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                  key_encipherment=False, data_encipherment=False, key_agreement=False,
                  key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False),
                  critical=True)
              .sign(ca_key, hashes.SHA256()))
        cert = (x509.CertificateBuilder().subject_name(leaf_name).issuer_name(ca_name)
                .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(minutes=5))
                .not_valid_after(now + dt.timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip) for ip in ips]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(ca_key, hashes.SHA256()))
        # Never persist the CA signing key and never trust this CA globally.
        for path, content in ((ca_path, ca.public_bytes(serialization.Encoding.PEM)),
                              (cert_path, cert.public_bytes(serialization.Encoding.PEM)),
                              (key_path, leaf_key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))):
            with path.open("xb") as file:
                file.write(content)
            path.chmod(0o600)
    print("Public debug CA:", ca_path.as_posix())
    print("Add these paths to the local .env:")
    print("KALLAH_LOCAL_TLS_CERT=" + cert_path.as_posix())
    print("KALLAH_LOCAL_TLS_KEY=" + key_path.as_posix())
    print("Certificate IPs:", ", ".join(map(str, ips)))


def main():
    if ROOT.name != "api.kallah.in":
        raise RuntimeError("Run from the approved api.kallah.in folder")
    parser = argparse.ArgumentParser()
    parser.add_argument("--lan-ip", action="append", default=[])
    args = parser.parse_args()
    allowed = [ipaddress.ip_network(cidr) for cidr in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    ips = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("10.0.2.2")}
    for raw in args.lan_ip:
        ip = ipaddress.ip_address(raw)
        if ip.version != 4 or not any(ip in subnet for subnet in allowed):
            raise ValueError("Use a private LAN IPv4 address")
        ips.add(ip)
    setup_tls(sorted(ips))
    setup_vscode()
    print("VS CODE CONFIGURED:", sys.executable)
    print("No .env, hosting data, Git branches or OS trust store changed.")


if __name__ == "__main__":
    main()
