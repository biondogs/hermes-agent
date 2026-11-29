"""Create a throwaway CA + server cert for the mock TLS endpoint."""
import pathlib
import subprocess


def make_certs(outdir):
    outdir = pathlib.Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    key = outdir / "key.pem"
    cert = outdir / "cert.pem"
    ca = outdir / "ca.pem"
    subprocess.check_call([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "1",
        "-subj", "/CN=api.anthropic.com",
        "-addext", "subjectAltName=DNS:api.anthropic.com,DNS:platform.claude.com,DNS:console.anthropic.com",
    ])
    subprocess.check_call(["cp", str(cert), str(ca)])
    return cert, key, ca


if __name__ == "__main__":
    import sys
    c, k, ca = make_certs(sys.argv[1])
    print(c, k, ca)
