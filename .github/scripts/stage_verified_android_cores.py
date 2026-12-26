#!/usr/bin/env python3
"""Stage and verify the exact native core bytes from the verified base APK."""
from __future__ import annotations
import argparse, hashlib, json, pathlib, re, struct, subprocess, zipfile

BASE_APK = "5ae3828947ac94bb937c5a6a8cfa37e47fa2a04cf36a5928e4be66f938297e2c"
BASE_INVENTORY = "7b95b1b8cf738206039963e880683beae095715449e0600a566ce85a335dcf05"
NOTICE = "49a374eabf01f424a2d8a09301b368402bc317c1a4e6173167784879c859f509"
ABIS = {"arm64-v8a":(2,183),"armeabi-v7a":(1,40),"x86_64":(2,62)}
LIBS=("libclient-android-{abi}.so","libcsqtt219.so","libcsqttr-android-{abi}.so",
      "librovs-android-{abi}.so","libcsqtt-link.so","libtots.so","libjorey.so",
      "liblalune_dns.so","liblalune_soar.so","liblalune_soar_tun.so")

def need(ok, message):
    if not ok: raise SystemExit(message)

def sha(path):
    with path.open("rb") as f: return hashlib.file_digest(f,"sha256").hexdigest()

def inventory(base):
    apk=base/"android-unsigned.apk"
    report=base/"Output/UNSIGNED_INVENTORY.json"
    notices=base/"Output/THIRD_PARTY_NOTICES.txt"
    need(sha(apk)==BASE_APK and sha(report)==BASE_INVENTORY and sha(notices)==NOTICE,"Verified source artifact bytes do not match")
    data=json.loads(report.read_text())
    need(data["result"]=="NOT_RELEASE_READY_UNSIGNED" and data["sha256"]==BASE_APK,"Unexpected base inventory")
    items={r["path"]:r for r in data["native_components"]}
    expected={f"lib/{abi}/{name.format(abi=abi)}" for abi in ABIS for name in LIBS}
    need(set(items)==expected and len(data["native_components"])==30,"Invalid base core list")
    return apk,notices,items

def read_core(z, name, item):
    raw=z.read(name)
    abi=name.split("/")[1]
    cls,machine=ABIS[abi]
    need(len(raw)==item["size"] and hashlib.sha256(raw).hexdigest()==item["sha256"],f"Core bytes changed: {name}")
    need(raw[:4]==b"\x7fELF" and raw[4]==cls and raw[5]==1 and struct.unpack_from("<H",raw,18)[0]==machine,f"Wrong native architecture: {name}")
    return raw

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--base",type=pathlib.Path,required=True)
    parser.add_argument("--variant",choices=["test","j5"],required=True)
    parser.add_argument("--stage",type=pathlib.Path)
    parser.add_argument("--apk",type=pathlib.Path)
    parser.add_argument("--aapt")
    parser.add_argument("--report",type=pathlib.Path)
    parser.add_argument("--tag")
    parser.add_argument("--commit")
    args=parser.parse_args()
    base_apk,notice,items=inventory(args.base)
    abis=tuple(ABIS) if args.variant=="test" else ("armeabi-v7a",)
    chosen={n:r for n,r in items.items() if n.split("/")[1] in abis}
    if args.stage:
        with zipfile.ZipFile(base_apk) as z:
            need(len(z.namelist())==len(set(z.namelist())),"Duplicate base APK paths")
            for n,r in chosen.items():
                dest=args.stage / n.removeprefix("lib/")
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(read_core(z,n,r)); dest.chmod(0o755)
        print(f"Staged {len(chosen)} exact verified native binaries; package is built from source, not patched.")
        return
    need(args.apk is not None and args.aapt and args.report and args.tag and args.commit,"Missing verification arguments")
    need(args.tag==f"1.2.9-{args.commit[:7]}","Incorrect prerelease tag")
    badging=subprocess.check_output([args.aapt,"dump","badging",str(args.apk)],text=True)
    package="com.lalune.lalune."+args.variant
    m=re.search(r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']*)'",badging,re.M)
    need(m and m[1]==package and int(m[2])==1002009 and m[3]=="1.2.9","Package/version mismatch")
    need("sdkVersion:'24'" in badging,"Wrong Android min SDK")
    with zipfile.ZipFile(args.apk) as z:
        names=z.namelist()
        need(len(names)==len(set(names)) and z.testzip() is None,"Bad APK ZIP/duplicate/CRC")
        actual_abis={n.split("/")[1] for n in names if re.match(r"^lib/[^/]+/",n)}
        need(actual_abis==set(abis),f"ABI mismatch: {actual_abis}")
        need(not any(re.search(r"/lib(mrtt|mdtt|wdtt)\.so$",n) for n in names),"Retired core present")
        for n,r in chosen.items(): read_core(z,n,r)
        for abi in abis:
            for n in ["libapp.so","libflutter.so"]:
                need(f"lib/{abi}/{n}" in names,f"Missing Flutter library {abi}/{n}")
        need(z.read("assets/THIRD_PARTY_NOTICES.txt")==notice.read_bytes(),"Notice mismatch")
        for n in ("assets/SmartTunnel.lua","assets/csqtt_decode.lua","AndroidManifest.xml"): need(n in names,f"Missing {n}")
    manifest=subprocess.check_output([args.aapt,"dump","xmltree",str(args.apk),"AndroidManifest.xml"],text=True)
    need("android.permission.BIND_VPN_SERVICE" in manifest and "LaLuneVpnService" in manifest,"VPN service missing")
    perms=sorted(l.strip() for l in subprocess.check_output([args.aapt,"dump","permissions",str(args.apk)],text=True).splitlines() if l.startswith("uses-permission"))
    data={"result":"PASS_UNSIGNED_COMPATIBILITY_BUILD","variant":args.variant,"application_id":package,
          "source_commit":args.commit,"release_tag":args.tag,"version_name":"1.2.9","version_code":1002009,"min_sdk":24,
          "apk_sha256":sha(args.apk),"apk_size":args.apk.stat().st_size,"abis":list(abis),"permissions":perms,
          "base_apk_sha256":BASE_APK,"base_inventory_sha256":BASE_INVENTORY,"notice_sha256":NOTICE,
          "native_components":list(chosen.values()),"physical_device_test":False}
    args.report.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:v for k,v in data.items() if k!="native_components"},ensure_ascii=False,indent=2))
    print("INVENTORY_SHA256="+sha(args.report), "CORE_COUNT="+str(len(chosen)))

if __name__=="__main__": main()
