import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from typing import TypedDict

from build_common.registry_cache import RegistryCache
from build_common.release_cache import Asset, Receipt, ReleaseCache
from intake import bootstrap, extract_tar, fetch, setup, stage_signing
from plan import ROOT, SMOKE, Stage
from verify import ELF_MACHINES


OUT = ROOT / "out"
INPUTS = OUT / "inputs"
ABI = os.environ.get("WEBVIEW_ABI") or "x86_64"
BUILD = OUT / ("build" if ABI == "x86_64" else f"build-{ABI}")
STATE = OUT / "hosted"
ARCHIVES = OUT / "archives"
TOOLCHAIN = "toolchain-x86_64-aarch64.tar.zst"


class Job(TypedDict):
    name: str
    release: int
    hit: Receipt | None
    upstream: dict[str, Receipt]


class Matrices(TypedDict):
    prepare: list[str]
    native: list[str]


def branch_cache(branch: str) -> ReleaseCache:
    stem = re.sub(r"[^a-z0-9-]", "-", branch.lower())[:33]
    return ReleaseCache(
        os.environ["GITHUB_REPOSITORY"],
        branch,
        project="WebView",
        stem=f"debian-{stem}",
    )


def install_github_cli() -> None:
    lock: dict[str, dict[str, str]] = json.loads(
        (ROOT / "locks/inputs.json").read_text(encoding="utf-8")
    )
    spec = lock["github_cli"]
    archive = fetch(ARCHIVES, spec["url"], spec["sha256"])
    destination = STATE / "bin"
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as bundle:
        binary = bundle.extractfile(f"gh_{spec['version']}_linux_amd64/bin/gh")
        if binary is None:
            raise ValueError("The locked GitHub CLI archive has no executable")
        with binary, (destination / "gh").open("wb") as output:
            shutil.copyfileobj(binary, output)
    (destination / "gh").chmod(0o755)
    with Path(os.environ["GITHUB_PATH"]).open("a", encoding="utf-8") as paths:
        print(destination, file=paths)


def job_output(name: str, value: str) -> None:
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"{name}={value}", file=output)


def emit_matrices() -> None:
    stages = load_plan()
    matrices = Matrices(
        prepare=sorted(name for name in stages if re.fullmatch(r"prepare-\d+", name)),
        native=sorted(name for name in stages if re.fullmatch(r"native-\d+", name)),
    )
    if not all(matrices.values()):
        raise ValueError("The Ninja plan must include preparation and native shards")
    job_output("matrices", json.dumps(matrices, separators=(",", ":")))


def stage_asset(stage: str, abi: str) -> str:
    suffix = "" if abi == "x86_64" else f"-{abi}"
    return f"plan{suffix}.json" if stage == "plan" else f"{stage}{suffix}.tar.zst"


def lookup(cache: ReleaseCache, stage: str) -> None:
    upstream: dict[str, Receipt] = {}
    name = TOOLCHAIN if stage == "toolchain" else stage_asset(stage, ABI)
    if stage == "toolchain":
        release = cache.ensure()
        hit = cache.lookup(release, name)
        job_output("release", str(release))
    else:
        release = int(os.environ["CACHE_RELEASE"])
        assets: dict[str, Asset] = cache.assets(release)
        hit = cache.lookup(release, name, assets=assets)
        if hit is None:
            toolchain = cache.lookup(release, TOOLCHAIN, assets=assets)
            if toolchain is None:
                raise ValueError(
                    "Missing build toolchain in the branch's draft Release"
                )
            if stage != "plan":
                plan = cache.lookup(release, stage_asset("plan", ABI), assets=assets)
                if plan is None:
                    raise ValueError("The plan was removed during the build")
                cache.fetch(plan, STATE / "plan.json")
                upstream = lookup_prerequisites(cache, release, assets, stage)
            cache.fetch(toolchain, STATE / TOOLCHAIN)
        elif stage == "plan":
            cache.fetch(hit, STATE / "plan.json")

    job = Job(name=name, release=release, hit=hit, upstream=upstream)
    (STATE / "job.json").write_text(json.dumps(job), encoding="utf-8")
    job_output("hit", "true" if hit else "false")
    print(f"{'Reuse' if hit else 'Build'} {name} in draft {release}")


def lookup_prerequisites(
    cache: ReleaseCache, release: int, assets: dict[str, Asset], stage: str
) -> dict[str, Receipt]:
    matrices: Matrices = json.loads(os.environ["BUILD_MATRICES"])
    parents: dict[str, list[str]] = {
        "smoke": [],
        "prepare-base": [],
        **{name: ["prepare-base"] for name in matrices["prepare"]},
        "prepare-finish": matrices["prepare"],
        **{name: ["prepare-finish"] for name in matrices["native"]},
        "java": ["prepare-finish"],
        "link": matrices["native"],
        "apk": ["link", "java"],
    }

    upstream: dict[str, Receipt] = {}

    def dependencies(job: str) -> None:
        for parent in parents[job]:
            if parent not in upstream:
                dependencies(parent)
                receipt = cache.lookup(release, stage_asset(parent, ABI), assets=assets)
                if receipt is None:
                    raise ValueError(f"Missing upstream handoff for {parent}")
                upstream[parent] = receipt

    dependencies(stage)
    return upstream


def load_job() -> Job:
    job: Job = json.loads((STATE / "job.json").read_text(encoding="utf-8"))
    return job


def cache_chromium(
    package: str,
    source: dict[str, str],
    cache: RegistryCache,
    source_url: str,
    *,
    populate: bool,
    needed: bool,
) -> None:
    revision = source["commit"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(f"Invalid Chromium commit {revision}")
    reference = f"{package}:{revision}"
    digest = cache.resolve(reference)
    if digest is None and not populate:
        raise ValueError(f"Missing {reference}; the inputs job fills the source cache")

    filename = "chromium.tar.gz"
    if digest is None:
        print(f"Fetch Chromium {revision} from Gitiles", flush=True)
        archive = fetch(
            ARCHIVES,
            source["url"],
            source["sha256"],
            tree_digest=source["tree_sha256"],
        )
        with TemporaryDirectory(dir=ARCHIVES) as directory:
            artifact = Path(directory) / filename
            artifact.hardlink_to(archive)
            cache.publish_missing(
                reference,
                artifact.parent,
                [f"{artifact.name}:application/gzip"],
                artifact_type="application/vnd.aosstudio.chromium.source.v1",
                source_url=source_url,
            )
    elif needed:
        with TemporaryDirectory(dir=ARCHIVES) as directory:
            cache.pull(f"{package}@{digest}", Path(directory))
            (Path(directory) / filename).replace(ARCHIVES / source["sha256"])
    else:
        print(f"Reuse {reference}@{digest}", flush=True)


def restore_input_archives(archive: Path, chromium_digest: str) -> None:
    with tarfile.open(archive, "r:") as bundle:
        members = bundle.getmembers()
        names = {member.name for member in members}
        if (
            not members
            or len(members) != len(names)
            or chromium_digest in names
            or any(
                not member.isfile()
                or not re.fullmatch(r"[0-9a-f]{40,128}", member.name)
                for member in members
            )
        ):
            raise ValueError("Invalid WebView input archive cache")
        bundle.extractall(ARCHIVES, members=members, filter="data")


def setup_cached_inputs(*, populate: bool) -> None:
    lock: dict[str, dict[str, str]] = json.loads(
        (ROOT / "locks/inputs.json").read_text(encoding="utf-8")
    )
    chromium = lock["chromium"]
    inputs = {
        "chromium": chromium["commit"],
        "dependencies": json.loads(
            (ROOT / "locks/dependencies.json").read_text(encoding="utf-8")
        ),
        "jdk": lock["jdk"],
        "ndk_media_header": {
            name: lock["ndk"][name]
            for name in ("media_header_url", "media_header_sha256")
        },
    }
    tag = sha256(
        json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    repo = os.environ["GITHUB_REPOSITORY"]
    registry = f"ghcr.io/{repo.lower()}"
    source_url = f"https://github.com/{repo}"
    package = f"{registry}-build-inputs"
    reference = f"{package}:v2-{tag}"
    cache = RegistryCache([])
    digest = cache.resolve(reference)
    if digest is None and not populate:
        raise ValueError(
            f"Missing {reference}; the inputs job fills the input archive cache"
        )

    ARCHIVES.mkdir(parents=True, exist_ok=True)
    cache_chromium(
        f"{registry}-chromium-source",
        chromium,
        cache,
        source_url,
        populate=populate,
        needed=not populate or digest is None,
    )
    if digest is None:
        with TemporaryDirectory(dir=ARCHIVES) as directory:
            work = Path(directory)
            seed = work / "archives"
            seed.mkdir()
            chromium_archive = ARCHIVES / chromium["sha256"]
            (seed / chromium_archive.name).hardlink_to(chromium_archive)
            releases = work / "releases"
            setup(INPUTS, seed, releases)
            archive = work / "build-inputs.tar"
            with tarfile.open(archive, "w") as bundle:
                for path in sorted(seed.iterdir()):
                    if path.name == chromium_archive.name:
                        continue
                    entry = tarfile.TarInfo(path.name)
                    with path.open("rb") as stream:
                        entry.size = path.stat().st_size
                        bundle.addfile(entry, stream)
            cache.publish_missing(
                reference,
                archive.parent,
                [f"{archive.name}:application/vnd.oci.image.layer.v1.tar"],
                artifact_type="application/vnd.aosstudio.webview.build-inputs.v1",
                source_url=source_url,
            )
    elif not populate:
        with TemporaryDirectory(dir=ARCHIVES) as directory:
            work = Path(directory)
            cache.pull(f"{package}@{digest}", work)
            restore_input_archives(work / "build-inputs.tar", chromium["sha256"])
            (work / "build-inputs.tar").unlink()
            # Intake verifies restored files and fetches the rolling releases directly.
            setup(INPUTS, ARCHIVES, work / "releases")
    else:
        print(f"Reuse {reference}@{digest}", flush=True)


def load_plan() -> dict[str, Stage]:
    plan: dict[str, Stage] = json.loads(
        (STATE / "plan.json").read_text(encoding="utf-8")
    )
    return plan


def restore(cache: ReleaseCache, stage: str) -> None:
    job = load_job()
    if hit := job["hit"]:
        if stage != "apk":
            raise ValueError("Only APK verification restores a cached job's own output")
        archive = STATE / "result.tar.zst"
        cache.fetch(hit, archive)
        extract_tar(archive, BUILD)
        return

    archive = STATE / "handoff.tar.zst"
    restored: list[str] = []
    stages = load_plan()
    for name, receipt in job["upstream"].items():
        cache.fetch(receipt, archive)
        extract_tar(archive, BUILD)
        archive.unlink()
        restored.extend(stages[name]["outputs"])
    (STATE / "restored.txt").write_text("\n".join(restored), encoding="utf-8")


def build_environment() -> dict[str, str]:
    return os.environ | {
        "CHROMIUM_SRC": str(INPUTS / "chromium"),
        "ANDROID_HOME": str(INPUTS / "sdk"),
        "ANDROID_SDK_ROOT": str(INPUTS / "sdk"),
        "CLANG_ROOT": str(INPUTS / "clang"),
        "GN": str(INPUTS / "gn/gn"),
        "JAVA_HOME": str(INPUTS / "jdk"),
        "PYTHON": sys.executable,
        "JOBS": "4",
        "WEBVIEW_ABI": ABI,
    }


def build(stage: str) -> None:
    env = build_environment()
    if stage == "toolchain":
        with TemporaryDirectory(dir=OUT) as directory:
            bootstrap(INPUTS, OUT / "bootstrap", ARCHIVES, Path(directory))
        subprocess.run(
            [
                "tar",
                "--zstd",
                "--create",
                "--file",
                STATE / "result.tar.zst",
                "--directory",
                INPUTS,
                "gn",
                "clang",
            ],
            check=True,
        )
        return
    if stage == "plan":
        subprocess.run(
            [
                sys.executable,
                ROOT / "scripts/plan.py",
                "generate",
                "--build",
                BUILD,
                "--plan",
                STATE / "plan.json",
            ],
            check=True,
            env=env,
        )
        return
    subprocess.run(
        [
            sys.executable,
            ROOT / "scripts/plan.py",
            "run",
            "--build",
            BUILD,
            "--plan",
            STATE / "plan.json",
            "--stage",
            stage,
            "--restored",
            STATE / "restored.txt",
        ],
        check=True,
        env=env,
    )
    outputs = load_plan()[stage]["outputs"]
    if stage == "apk":
        subprocess.run(
            ["bash", ROOT / "scripts/build.sh", "finalize"], check=True, env=env
        )
        subprocess.run(
            [
                "bash",
                ROOT / "scripts/package.sh",
                "archive",
                BUILD,
                ROOT / "locks/inputs.json",
                STATE / "result.tar.zst",
            ],
            check=True,
        )
        return
    elif stage == "smoke":
        outputs = list(SMOKE)
    files = STATE / "outputs.txt"
    files.write_bytes(b"\0".join(os.fsencode(path) for path in outputs) + b"\0")
    subprocess.run(
        [
            "tar",
            "--zstd",
            "--create",
            "--file",
            STATE / "result.tar.zst",
            "--directory",
            BUILD,
            "--null",
            "--files-from",
            files,
        ],
        check=True,
    )


def prepare_nightly(cache: ReleaseCache) -> None:
    selected: list[str] = json.loads(os.environ["BUILD_ABIS"])
    release = int(os.environ["CACHE_RELEASE"])
    assets = cache.assets(release)
    archives = []
    for abi in selected:
        name = stage_asset("apk", abi)
        candidate = cache.lookup(release, name, assets=assets)
        if candidate is None:
            raise ValueError(f"Missing verified Nightly candidate {name}")
        archive = OUT / f"aosstudio-webview-{abi}.tar.zst"
        cache.fetch(candidate, archive)
        archives.append(archive)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print("assets<<EOF", *archives, "EOF", sep="\n", file=output)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a stage of the GitHub-hosted WebView build."
    )
    parser.add_argument(
        "action",
        choices=(
            "lookup",
            "setup",
            "verify-setup",
            "configure",
            "restore",
            "build",
            "upload",
            "matrices",
            "verify",
            "install-github-cli",
            "prepare-nightly",
        ),
    )
    parser.add_argument("stage")
    args = parser.parse_args()
    if ABI not in ELF_MACHINES:
        parser.error(f"Unsupported WebView ABI: {ABI}")
    STATE.mkdir(parents=True, exist_ok=True)
    match args.action:
        case "install-github-cli":
            install_github_cli()
        case "lookup" | "restore" | "upload":
            cache = branch_cache(os.environ["GITHUB_REF_NAME"])
            if args.action == "lookup":
                lookup(cache, args.stage)
            elif args.action == "restore":
                restore(cache, args.stage)
            else:
                job = load_job()
                path = STATE / (
                    "plan.json" if args.stage == "plan" else "result.tar.zst"
                )
                cache.store(job["release"], job["name"], path)
        case "setup":
            if args.stage != "inputs":
                toolchain = STATE / TOOLCHAIN
                extract_tar(toolchain, INPUTS)
                toolchain.unlink()
            setup_cached_inputs(populate=args.stage == "inputs")
            if args.stage == "apk":
                stage_signing(INPUTS, ARCHIVES)
        case "verify-setup":
            with TemporaryDirectory(dir=OUT) as directory:
                setup(INPUTS, ARCHIVES, Path(directory), verify_only=True)
        case "configure":
            subprocess.run(
                ["bash", ROOT / "scripts/build.sh", "configure"],
                check=True,
                env=build_environment(),
            )
        case "build":
            build(args.stage)
        case "matrices":
            emit_matrices()
        case "verify":
            subprocess.run(
                [
                    sys.executable,
                    ROOT / "scripts/verify.py",
                    "--abi",
                    ABI,
                    "--apk",
                    BUILD / "apks/SystemWebView64.apk",
                    "--sdk",
                    INPUTS / "sdk",
                ],
                check=True,
                env=build_environment(),
            )
        case "prepare-nightly":
            prepare_nightly(branch_cache(os.environ["GITHUB_REF_NAME"]))


if __name__ == "__main__":
    main()
