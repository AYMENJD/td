import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path.cwd()
TEMP = Path(os.environ["RUNNER_TEMP"])
FIXTURE = ".github/scripts/path-test"
OLD_COMMIT = "edef17ec"  # contains the version with COMPILE_LANGUAGE
WINDOWS = os.name == "nt"


def report(text):
    print("RESULT: " + text, flush=True)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(f"* {text}\n")


def run(*args, check=True, capture=False):
    print("+", args, flush=True)
    result = subprocess.run(list(map(str, args)), text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.STDOUT if capture else None)
    if capture:
        print(result.stdout, flush=True)
    if check and result.returncode:
        raise SystemExit(f"Command failed with exit code {result.returncode}")
    return result


def paths(binary):
    data = binary.read_bytes().replace(b"\\", b"/").lower()
    absolute = re.findall(re.escape(ROOT.as_posix().lower().encode()) + rb"/[\x20-\x7e]*", data)
    relative = set(re.findall(rb"(?<![\x21-\x7e])(?:td|tdutils|tdactor|tddb|tdnet|tde2e)/[\x21-\x7e]*\.(?:cpp|hpp|h)\0", data))
    return absolute, relative


def flag_check(args, generator):
    command = [args.cmake, f"-H{ROOT / '.github/scripts/flag-check'}", *generator]
    if WINDOWS:
        result = run(*command, f"-B{TEMP / 'flag-check-raw'}", check=False, capture=True)
        aborted = result.returncode != 0 and "Invalid character escape" in result.stdout
        report(f"flag check with the real path: CMake is aborted by backslashes: {aborted}")
        assert aborted
        result = run(*command, f"-B{TEMP / 'flag-check-escaped'}", "-DESCAPE_BACKSLASHES=ON", check=False, capture=True)
        values = dict(re.findall(r"RESULT (REAL_\w+)=(\d)", result.stdout))
        report(f"flag check with the real path and escaped backslashes: {values if result.returncode == 0 else 'CMake is aborted'}")
        assert result.returncode != 0 or "0" in values.values()
        command.append("-DSKIP_REAL_FLAG=ON")
    out = run(*command, f"-B{TEMP / 'flag-check'}", capture=True).stdout
    values = dict(re.findall(r"RESULT (\w+)=(\d)", out))
    report(f"flag check: {values}")
    assert values["TEST_C"] == values["TEST_CXX"] == "1"
    if not WINDOWS:
        assert values["REAL_C"] == values["REAL_CXX"] == "0"


def configure(args, generator, build, *options, check=True):
    return run(args.cmake, f"-H{ROOT}", f"-B{build}", *generator, "-DCMAKE_BUILD_TYPE=Release", *options,
               check=check, capture=not check)


def small(args, generator):
    options = ["-DBUILD_TESTING=OFF", "-DTDUTILS_MIME_TYPE=OFF", "-DTDUTILS_USE_EXTERNAL_DEPENDENCIES=OFF",
               "-DCMAKE_DISABLE_FIND_PACKAGE_OpenSSL=ON"]
    with (ROOT / "tdutils/CMakeLists.txt").open("a") as file:
        file.write(f'\nadd_subdirectory("${{TDLib_SOURCE_DIR}}/{FIXTURE}" path-test)\n')
    if args.old_must_fail:
        setup = ROOT / "CMake/TdSetUpCompiler.cmake"
        current = setup.read_bytes()
        setup.write_bytes(subprocess.run(["git", "show", f"{OLD_COMMIT}:CMake/TdSetUpCompiler.cmake"], check=True,
                                         stdout=subprocess.PIPE).stdout)
        result = configure(args, generator, TEMP / "old version", *options, check=False)
        setup.write_bytes(current)
        report(f"old version with COMPILE_LANGUAGE: CMake exit code {result.returncode}, "
               f"COMPILE_LANGUAGE error: {'COMPILE_LANGUAGE' in result.stdout}")
        assert result.returncode != 0 and "COMPILE_LANGUAGE" in result.stdout
    for variant in ("baseline", "patched"):
        build = TEMP / f"small {variant}"
        disabled = ["-DHAVE_C_SOURCE_PATH_FLAG=OFF", "-DHAVE_CXX_SOURCE_PATH_FLAG=OFF"] if variant == "baseline" else []
        configure(args, generator, build, *options, *disabled)
        run(args.cmake, "--build", build, "--config", "Release", "--target", "path_test")
        name = "path_test.exe" if WINDOWS else "path_test"
        binary = next(path for path in (build / "tdutils/path-test").rglob(name) if path.is_file())
        absolute, relative = paths(binary)
        report(f"path_test with tdutils, {variant}: {len(absolute)} absolute source paths, {len(relative)} relative")
        data = binary.read_bytes().replace(b"\\", b"/").lower()
        prefix = "" if variant == "patched" else ROOT.as_posix().lower() + "/"
        for label, source in (("c++", "main.cpp"), ("c", "source.c")):
            assert f"{label} source: {prefix}{FIXTURE}/{source}".encode() + b"\0" in data, (variant, source)
        assert (len(absolute) == 0) == (variant == "patched"), absolute[:5]


def full(args, generator):
    build = ROOT / "build"
    configure(args, generator, build)
    run(args.cmake, "--build", build, "--config", "Release", "--target", "tdjson",
        *(["--", "/m", "/v:m"] if WINDOWS else ["--", "-j4"]))
    name = "tdjson.dll" if WINDOWS else "libtdjson.so"
    binary = next(path for path in build.rglob(name))
    absolute, relative = paths(binary)
    report(f"full TDLib, {name} ({binary.stat().st_size} bytes): {len(absolute)} absolute source paths, "
           f"{len(relative)} different relative source paths")
    for path in sorted(relative)[:5] + absolute[:10]:
        print("  ", path, flush=True)
    evidence = TEMP / "evidence"
    evidence.mkdir(exist_ok=True)
    shutil.copy2(binary, evidence)
    assert not absolute
    assert sum(path.startswith(b"td/telegram/") for path in relative) > 50, "expected source paths are missing"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("small", "full"))
    parser.add_argument("--cmake", default="cmake")
    parser.add_argument("--generator", nargs="+", required=True)
    parser.add_argument("--option", action="append", default=[])
    parser.add_argument("--old-must-fail", action="store_true")
    args = parser.parse_args()
    assert " " in str(ROOT)
    version = subprocess.run([args.cmake, "--version"], check=True, stdout=subprocess.PIPE, text=True).stdout.split("\n")[0]
    report(f"{version}, {' '.join(args.generator)}, source directory \"{ROOT}\"")
    generator = ["-G", args.generator[0]] + (["-A", args.generator[1]] if len(args.generator) > 1 else []) + args.option
    flag_check(args, generator)
    small(args, generator) if args.mode == "small" else full(args, generator)


if __name__ == "__main__":
    main()
