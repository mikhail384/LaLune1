#!/usr/bin/env python3
"""Verify a complete LaLune Android integration candidate and published baselines.

No credentials are read. Only pinned public prior APKs are fetched to verify
version and signer continuity. A mismatch for the same package fails the gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import struct
import subprocess
import tempfile
import zipfile

BASELINES = [
  ("1.1.32", "LaLune-Android.apk", "8350aaeee96f56a0c7b5b58007caa7bf5803ca87240bc77bbbbab75d39ad50f5", 109343866),
  ("1.1.32", "LaLune-J5.apk", "1ae0838b46b218d50f644d78ba48d0a63c3eeca8625323f79f05a6253563", 50433949),
  ("1.1.33", "LaLune-Android.apk", "6933e780d5e19271639fb290a168190dfad59ba2bbb649af562fa3aaa6b2f9a5", 50326602),
  ("1.1.33", "LaLune-J5.apk", "effb66472786014e0bd11105d046b486851da2bf0e44bd01ecfc09eb19748466", 45804656),
]
ABIS = {"arm64-v8a": (2, 183), "armeabi-v7a": (1, 40), "x86_64": (2, 62)}
LIBS = (
  "libclient-android-{abi}.so", "libcsqtt219.so",
  "libcsqttr-android-{abi}.so", "librovs-android-{abi}.so",
  "libcsqtt-link.so", "libtots.so", "libjorey.so",
  "liblalune_dns.so", "liblalune_soar.so", "liblalune_soar_tun.so",
)

def run(*args: str) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT)

def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)

def sha256(path: pathlib.Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def infos(aapt: str, apksigner: str, apk: pathlib.Path) -> dict:
    badging = run(aapt, "dump", "badging", str(apk))
    m = re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']*)'", badging, re.M)
    require(m is not None, f"Could not identify package/version: {apk.name}")
    min_sdk = re.search(r"^sdkVersion:'([0-9]+)'", badging, re.M)
    require(min_sdk is not None, f"Could not identify min SDK: {apk.name}")
    native = re.search(r"^native-code:\s*(.*)$", badging, re.M)
    signed = run(apksigner, "verify", "--verbose", "--print-certs", str(apk))
    certs = sorted(set(re.findall(r"^Signer #[0-9]+ certificate SHA-256 digest: ([0-9a-fA-F]{64})\s*$", signed, re.M | re.I)))
    require(bool(certs), f"No verified signer SHA256: {apk.name}")
    return {
        "package": m[1], "version_code": int(m[2]), "version_name": m[3],
        "min_sdk": int(min_sdk[1]), "native_abis": re.findall(r"'([^']+)'", native[1]) if native else [],
        "certificate_sha256": [c.lower() for c in certs],
        "sha256": sha256(apk), "size": apk.stat().st_size,
    }

def verify_native(apk: pathlib.Path, notices: pathlib.Path) -> list[dict]:
    result = []
    with zipfile.ZipFile(apk) as z:
        names = z.namelist()
        require(len(names) == len(set(names)), "Duplicate paths in APK")
        require(z.testzip() is None, "APK ZIP CRC verification failed")
        for path in names:
            require(not re.search(r"/lib(mrtt|mdtt|wdtt)\.so$", path), f"Retired core present: {path}")
        for abi, (elf_class, machine) in ABIS.items():
            for pattern in LIBS:
                name = f"lib/{abi}/{pattern.format(abi=abi)}"
                require(name in names, f"Missing required native core: {name}")
                with z.open(name) as f:
                    header = f.read(64)
                    require(len(header) >= 20 and header[:4] == b"\x7fELF", f"Not ELF: {name}")
                    require(header[4] == elf_class and header[5] == 1, f"Wrong ELF class/encoding: {name}")
                    require(struct.unpack_from("<H", header, 18)[0] == machine, f"Wrong ELF machine: {name}")
                    digest = hashlib.sha256(header)
                    size = len(header)
                    while chunk := f.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
                    require(size > 0 and size == z.getinfo(name).file_size, f"Truncated core: {name}")
                    result.append({"path": name, "elf_machine": machine, "size": size, "sha256": digest.hexdigest()})
            for needed in (f"lib/{abi}/libapp.so", f"lib/{abi}/libflutter.so"):
                require(needed in names, f"Missing Flutter library: {needed}")
        for content in ("AndroidManifest.xml", "assets/SmartTunnel.lua", "assets/csqtt_decode.lua", "assets/THIRD_PARTY_NOTICES.txt"):
            require(content in names, f"Missing APK resource: {content}")
        require(z.read("assets/THIRD_PARTY_NOTICES.txt") == notices.read_bytes(), "Embedded license notices differ")
    return result

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apk", type=pathlib.Path, required=True)
    parser.add_argument("--aapt", required=True)
    parser.add_argument("--apksigner", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    args = parser.parse_args()
    require(re.fullmatch(r"[a-f0-9]{40}", args.commit) is not None, "Invalid source commit")
    require(args.tag == f"1.2.9-{args.commit[:7]}", "Incorrect candidate tag")
    current = infos(args.aapt, args.apksigner, args.apk)
    require(current["package"] == "com.lalune.lalune", "Production package mismatch")
    require(current["version_code"] == 1002009 and current["version_name"] == "1.2.9", "Incorrect version metadata")
    require(current["min_sdk"] == 24, "Unexpected minimum SDK")
    require(set(current["native_abis"]) == set(ABIS), "Unexpected candidate ABI set")
    manifest = run(args.aapt, "dump", "xmltree", str(args.apk), "AndroidManifest.xml")
    require("android.permission.BIND_VPN_SERVICE" in manifest and "LaLuneVpnService" in manifest, "VPN service or permission missing")
    native = verify_native(args.apk, args.report.parent / "THIRD_PARTY_NOTICES.txt")
    prior = []
    with tempfile.TemporaryDirectory(prefix="lalune-prior-apks-") as directory:
        for index, (tag, filename, digest, size) in enumerate(BASELINES):
            path = pathlib.Path(directory) / f"{index}-{filename}"
            url = f"https://github.com/mikhail384/LaLune1/releases/download/{tag}/{filename}"
            subprocess.run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "3",
                            "--max-time", "180", "--output", str(path), url], check=True)
            require(path.stat().st_size == size and sha256(path) == digest, f"Published baseline changed: {tag}/{filename}")
            old = infos(args.aapt, args.apksigner, path)
            same = old["package"] == current["package"]
            if same:
                require(current["version_code"] > old["version_code"], f"Version is not an upgrade from {tag}/{filename}")
                require(current["certificate_sha256"] == old["certificate_sha256"], f"Signing certificate mismatch with {tag}/{filename}; cannot publish as update")
            prior.append({"release": tag, "filename": filename, **old, "same_package": same,
                          "upgrade_certificate_version_match": same})
            path.unlink()
    require(any(old["same_package"] for old in prior), "No published baseline with matching production package")
    pins = {}
    for filename in ["Core/csqtt-core/release.json", "Core/csqtt-core/release-2.1.9.json",
                     "Core/csqttr-core/release.json", "Core/RoVS/release.json", "Core/ToTS/release.json"]:
        data = json.loads(pathlib.Path(filename).read_text())
        pins[filename] = {"repository": data["repository"], "tag": data["tag"], "commit": data["commit"]}
    report = {
        "result": "PASS_FULL_ANDROID_RELEASE_CANDIDATE_STATIC_VERIFICATION",
        "source_commit": args.commit, "tag": args.tag, "update_repository": "mikhail384/LaLune1",
        "apk": current, "native_components": native, "native_core_count": len(native),
        "previous_published_apks": prior, "release_pins": pins,
        "physical_device_test": "not performed; runtime VPN recovery and routing require physical QA",
        "scope": "Android only; no stable release or other-platform claim",
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("result", "source_commit", "tag", "apk", "native_core_count", "previous_published_apks")}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
