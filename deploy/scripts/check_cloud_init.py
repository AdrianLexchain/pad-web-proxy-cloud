"""Parse rendered cloud-init files (CI check): valid YAML, expected files, decodable env files.

    python deploy/scripts/check_cloud_init.py warehouse.yaml proxy.yaml
"""
import base64
import sys

import yaml

REQUIRED = {
    "warehouse": {"/etc/pad/dw.env": "DATABASE_URL=", "/opt/pad/run.sh": "docker run"},
    "proxy": {"/etc/pad/proxy.env": "UPSTREAMS=", "/opt/pad/run.sh": "docker run"},
}


def check(path: str) -> None:
    with open(path) as handle:
        text = handle.read()
    assert text.startswith("#cloud-config"), f"{path}: missing #cloud-config header"
    doc = yaml.safe_load(text)
    kind = "warehouse" if "dw.env" in text else "proxy"
    files = {}
    for item in doc["write_files"]:
        content = item["content"]
        if item.get("encoding") == "b64":
            content = base64.b64decode(content).decode()
        files[item["path"]] = content
    for file_path, needle in REQUIRED[kind].items():
        assert needle in files[file_path], f"{path}: {file_path} does not contain {needle}"
    assert "/opt/pad/run.sh" in doc["runcmd"]
    print(f"{path}: ok ({kind}, {len(files)} files)")


if __name__ == "__main__":
    for argument in sys.argv[1:]:
        check(argument)
