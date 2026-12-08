import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from typing import TypedDict
from zipfile import ZIP_STORED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
ELF_MACHINES = {"x86_64": 62, "arm64-v8a": 183}


class APK(TypedDict):
    filename: str
    package: str
    target_sdk: int


def check_sources() -> None:
    patch_root = ROOT / "patches"
    series = (patch_root / "series").read_text(encoding="utf-8").splitlines()
    if sorted(series) != sorted(path.name for path in patch_root.glob("*.patch")):
        raise ValueError("The patch series must list every patch exactly once")
    for filename in series:
        subprocess.run(
            ["git", "apply", "--numstat", patch_root / filename],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            check=True,
        )

    lock: dict[str, dict[str, str | int]] = json.loads(
        (ROOT / "locks/inputs.json").read_text(encoding="utf-8")
    )
    for name, values in lock.items():
        for key, value in values.items():
            if key.endswith("sha256") and not re.fullmatch(r"[0-9a-f]{64}", str(value)):
                raise ValueError(f"Invalid SHA-256 for {name}.{key}")
            if key.endswith("url") and not str(value).startswith("https://"):
                raise ValueError(f"Expected an HTTPS URL for {name}")


def verify_apk(apk: Path, sdk: Path, abi: str) -> None:
    lock = json.loads((ROOT / "locks/inputs.json").read_text(encoding="utf-8"))
    expected: APK = lock["apk"]
    tools = sdk / "build-tools" / lock["sdk"]["build_tools"]
    with ZipFile(apk) as archive:
        if archive.testzip() is not None:
            raise ValueError(f"Invalid ZIP CRC in {apk}")
        native = [
            entry
            for entry in archive.namelist()
            if entry.startswith("lib/") and entry.endswith(".so")
        ]
        abis = {entry.split("/")[1] for entry in native}
        if abis != {abi}:
            raise ValueError(f"Unexpected native ABIs: {sorted(abis)}")
        for entry in native:
            with archive.open(entry) as library:
                header = library.read(20)
            if (
                len(header) != 20
                or header[:6] != b"\x7fELF\x02\x01"  # 64-bit, little endian
                or int.from_bytes(header[18:20], "little") != ELF_MACHINES[abi]
            ):
                raise ValueError(f"Expected a {abi} ELF library in {entry}")
        for name in ("libwebviewchromium.so", "libcrashpad_handler_trampoline.so"):
            if archive.getinfo(f"lib/{abi}/{name}").compress_type != ZIP_STORED:
                raise ValueError(f"Expected an uncompressed native library: {name}")

    badging = subprocess.check_output(
        [tools / "aapt2", "dump", "badging", apk], text=True
    )
    manifest_fields = (
        f"package: name='{expected['package']}'",
        f"versionName='{lock['chromium']['version']}'",
        f"targetSdkVersion:'{expected['target_sdk']}'",
    )
    for field in manifest_fields:
        if field not in badging:
            raise ValueError(f"APK metadata does not contain {field}")
    subprocess.run([tools / "zipalign", "-c", "-P", "16", "4", apk], check=True)
    signing_env = os.environ.copy()
    if java_home := signing_env.get("JAVA_HOME"):
        signing_env["PATH"] = os.pathsep.join(
            (str(Path(java_home) / "bin"), signing_env.get("PATH", os.defpath))
        )
    signer = f"Signer #1 certificate SHA-256 digest: {lock['signing']['signer_sha256']}"
    for version, sdk_range in (
        (3, []),
        (2, ["--min-sdk-version", "24", "--max-sdk-version", "27"]),
    ):
        signing = subprocess.check_output(
            [
                tools / "apksigner",
                "verify",
                "--verbose",
                "--print-certs",
                *sdk_range,
                apk,
            ],
            text=True,
            env=signing_env,
        ).splitlines()
        if (
            f"Verified using v{version} scheme (APK Signature Scheme v{version}): true"
            not in signing
        ):
            raise ValueError(f"Expected an APK Signature Scheme v{version} signature")
        if "Number of signers: 1" not in signing or signer not in signing:
            raise ValueError("Expected the AVD WebView signing certificate")
    print(f"Verified {expected['package']} {lock['chromium']['version']} ({abi}).")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check the build inputs or an existing WebView APK."
    )
    parser.add_argument("--apk", type=Path)
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--abi", choices=ELF_MACHINES, default="x86_64")
    args = parser.parse_args()
    if args.apk is None:
        check_sources()
    elif args.sdk is None:
        parser.error("--apk requires --sdk")
    else:
        verify_apk(args.apk, args.sdk, args.abi)


if __name__ == "__main__":
    main()
