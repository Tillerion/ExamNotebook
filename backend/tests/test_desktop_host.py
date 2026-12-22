"""Offline desktop preflight checks. Never invoke Tailscale or system trust."""
import datetime as dt
from pathlib import Path
import sqlite3

import pytest

from desktop import personal_host as host


def test_node():
    state = {"BackendState": "Running", "Self": {
        "DNSName": "node.example.ts.net.", "TailscaleIPs": ["100.64.0.1", "fd00::1"]}}
    assert host.node(state) == ("100.64.0.1", "node.example.ts.net")
    for invalid in ({"DNSName": "node.example.ts.net.evil"},
                    {"DNSName": "-flag.example.ts.net"}, {"DNSName": "foo..ts.net"},
                    {"TailscaleIPs": ["100.128.0.1"]},
                    {"TailscaleIPs": ["100.64.0.1", "100.64.0.2"]}):
        with pytest.raises(ValueError):
            host.node(state | {"Self": state["Self"] | invalid})
    with pytest.raises(ValueError):
        host.node(state | {"BackendState": "Stopped"})


def test_missing_original_key(tmp_path):
    conn = sqlite3.connect(tmp_path / "workspace.sqlite3")
    conn.executescript("""
        CREATE TABLE provider_configs(api_key_encrypted TEXT);
        INSERT INTO provider_configs VALUES('synthetic');
    """)
    conn.close()
    with pytest.raises(ValueError):
        host.ensure_first_key(tmp_path, tmp_path)
    assert not (tmp_path / "master.key").exists()


def test_certificate_renewal(tmp_path, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    name = "node.example.ts.net"
    calls = []
    now = dt.datetime.now(dt.UTC)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])

    def issue(folder, days):
        key = ec.generate_private_key(ec.SECP256R1())
        leaf = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(123)
                .not_valid_before(now - dt.timedelta(hours=1))
                .not_valid_after(now + dt.timedelta(days=days))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
                .sign(key, hashes.SHA256()))
        pem = serialization.Encoding.PEM
        (folder / "node.crt").write_bytes(leaf.public_bytes(pem))
        (folder / "node.key").write_bytes(key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))

    def fake(args, **kwargs):
        calls.append(args)
        assert args[-1] == name
        issue(Path(args[3]).parent, 90)

    monkeypatch.setattr(host, "cli", lambda: "fixture")
    monkeypatch.setattr(host.subprocess, "run", fake)
    monkeypatch.setattr(host.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    issue(tmp_path, 2)
    host.certificate(tmp_path, name)
    host.certificate(tmp_path, name)
    assert len(calls) == 1
    with pytest.raises(ValueError):
        host.verify(tmp_path, "other.example.ts.net", 0)
