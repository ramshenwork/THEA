"""
The home's own keys, made on the hub with openssl. No certificate authority on
the internet is involved, and nothing is sent anywhere.

  ca.pem / ca.key     the home's private CA (keep ca.key offline once nodes are set up)
  hub.pem / hub.key   the hub's certificate, for the MQTT broker and the status page

Nodes pin ca.pem, so a device pretending to be the hub is refused.
"""

from __future__ import annotations

import secrets
import string
import subprocess
from pathlib import Path


def _run(*args: str) -> None:
    subprocess.run(args, check=True, capture_output=True)


def make_certs(folder: Path, host: str = "thea.local", days: int = 3650) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    ca_key, ca, key, csr, crt = (folder / n for n in
                                 ("ca.key", "ca.pem", "hub.key", "hub.csr", "hub.pem"))
    if not ca.exists():
        _run("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key))
        ca_csr, ca_ext = folder / "ca.csr", folder / "ca.ext"
        ca_ext.write_text("basicConstraints=critical,CA:TRUE,pathlen:0\n"
                          "keyUsage=critical,keyCertSign,cRLSign\n"
                          "subjectKeyIdentifier=hash\n")
        _run("openssl", "req", "-new", "-key", str(ca_key), "-subj", "/CN=THEA home CA",
             "-out", str(ca_csr))
        _run("openssl", "x509", "-req", "-in", str(ca_csr), "-signkey", str(ca_key), "-sha256",
             "-days", str(days), "-extfile", str(ca_ext), "-out", str(ca))
        ca_csr.unlink(missing_ok=True)
        ca_ext.unlink(missing_ok=True)
    _run("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
    _run("openssl", "req", "-new", "-key", str(key), "-subj", f"/CN={host}", "-out", str(csr))
    ext = folder / "hub.ext"
    ext.write_text(f"subjectAltName=DNS:{host},DNS:localhost,IP:127.0.0.1\n"
                   "basicConstraints=critical,CA:FALSE\n"
                   "keyUsage=critical,digitalSignature\n"
                   "extendedKeyUsage=serverAuth\n"
                   "subjectKeyIdentifier=hash\n"
                   "authorityKeyIdentifier=keyid,issuer\n")
    _run("openssl", "x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key),
         "-CAcreateserial", "-days", str(days), "-sha256", "-extfile", str(ext), "-out", str(crt))
    csr.unlink(missing_ok=True)
    ext.unlink(missing_ok=True)
    (folder / "ca.srl").unlink(missing_ok=True)
    for f in (ca_key, key):
        f.chmod(0o600)
    return [ca, crt, key]


def _secret(n: int, alphabet: str = string.ascii_letters + string.digits) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(n))


def node_secret(room: str) -> str:
    """Fresh, unique secrets for one node. Shown once; only the broker keeps a hash."""
    mqtt_pass, pop, ota = _secret(24), _secret(10), _secret(20)
    return f"""Node secrets for room '{room}' (shown once, keep them out of git):

1. On the hub, add the node's MQTT login (the broker stores only a hash):
   sudo mosquitto_passwd -b /etc/mosquitto/passwd {room} '{mqtt_pass}'

2. In firmware/room_node/include/node_config.h:
   #define THEA_ROOM    "{room}"
   #define MQTT_USER    "{room}"
   #define MQTT_PASS    "{mqtt_pass}"
   #define PROV_POP     "{pop}"
   #define OTA_PASSWORD "{ota}"

3. Paste data/tls/ca.pem into THEA_CA_PEM in the same file.

The setup code ({pop}) is what the phone app asks for when you give the node
its Wi-Fi. Without it, nobody nearby can take over the node during setup."""
