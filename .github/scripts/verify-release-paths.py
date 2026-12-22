import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess


CONFIGS = ("Release", "Debug", "MinSizeRel", "RelWithDebInfo")
DEBUG_CONFIGS = ("Debug", "RelWithDebInfo")
FIXTURE = ".github/scripts/path-test"
LOGGING = "tdutils/td/utils/logging.cpp"


def run(*args, capture=False):
    print("+", shlex.join(map(str, args)), flush=True)
    return subprocess.run(args, check=True, text=True, capture_output=capture).stdout


def llvm_tool(name):
    return shutil.which(name) or Path(os.environ["ProgramFiles"]) / "LLVM" / "bin" / (name + ".exe")


def source_paths(binary, root):
    data = binary.read_bytes().lower()
    prefix = (root.as_posix().lower() + "/").encode()
    matches = re.findall(re.escape(prefix) + rb"[\x20-\x7e]*", data.replace(b"\\", b"/"))
    wide = data.replace(b"\\\0", b"/\0")
    count = len(matches) + wide.count(prefix.decode().encode("utf-16-le"))
    return count, sorted({match.decode() for match in matches})


def inspect(executable, directory, root, platform, mapped, include_tdutils):
    directory.mkdir(parents=True, exist_ok=True)
    stripped = directory / executable.name
    shutil.copy2(executable, stripped)
    raw_count, _ = source_paths(executable, root)
    if platform == "windows":
        run(llvm_tool("llvm-strip"), "--strip-debug", stripped)
    elif platform == "android":
        run(android_tool("llvm-strip"), "--strip-all", stripped)
    elif platform == "wasm":
        llvm_strip = Path(os.environ["EMSDK"]) / "upstream/bin/llvm-strip"
        run(llvm_strip, "--strip-debug", stripped)
    elif platform in ("macos", "ios"):
        run("xcrun", "strip", "-S", "-x", stripped)
        run("xcrun", "lipo", "-archs", stripped)
    else:
        run("strip", "--strip-all", stripped)
    stripped_count, examples = source_paths(stripped, root)
    print(f"Checkout-path occurrences: {raw_count} before strip, {stripped_count} after strip", flush=True)
    for example in examples[:5]:
        print(f"  {example}", flush=True)

    contents = stripped.read_bytes().replace(b"\\", b"/").lower()
    prefix = "" if mapped else root.as_posix().lower() + "/"
    for label, filename in (("c++", "main.cpp"), ("c", "source.c")):
        value = f"{label} source: {prefix}{FIXTURE}/{filename}"
        assert value.encode() + b"\0" in contents, f"{stripped}: expected {value!r}"
        print(f"  {value}", flush=True)
    if include_tdutils:
        assert (prefix + LOGGING).encode() + b"\0" in contents, f"{stripped}: missing linked tdutils logging path"
        print(f"  Linked tdutils: {prefix + LOGGING}", flush=True)
    assert (stripped_count == 0) == mapped, f"{stripped}: unexpected checkout paths after stripping"

    return raw_count, stripped_count


def inspect_debug(executable, build, root, platform, evidence, mapped):
    if platform == "windows":
        pdb = executable.with_suffix(".pdb")
        dump = run(llvm_tool("llvm-pdbutil"), "dump", "-files", pdb, capture=True)
        paths = [line.strip() for line in dump.splitlines() if "main.cpp" in line.lower() or "source.c" in line.lower()]
        assert paths, f"{pdb}: source files missing from PDB"
        main = [line.replace("\\", "/").lower() for line in paths if "main.cpp" in line.lower()]
        absolute = any(root.as_posix().lower() + "/" + FIXTURE + "/main.cpp" in line for line in main)
        for line in paths:
            print(f"  PDB source file: {line}", flush=True)
        assert absolute != mapped, f"{pdb}: source paths did not match the expected MSVC behavior"
        return "rewritten" if mapped else "original"

    if platform == "macos":
        obj = build / "tdutils/path-test/CMakeFiles/path_test.dir/main.cpp.o"
        dump = run("xcrun", "dwarfdump", "--debug-line", obj, capture=True)
    else:
        dump = run("readelf", "--debug-dump=rawline", executable, capture=True)
    assert root.as_posix() in dump and "main.cpp" in dump, "original paths missing from DWARF line table"
    print("  Original checkout path present in DWARF line table", flush=True)
    (evidence / "debug-line.txt").write_text(dump, encoding="utf-8")
    return "original"


def android_tool(name):
    return Path(os.environ["ANDROID_NDK_LATEST_HOME"]) / "toolchains/llvm/prebuilt/linux-x86_64/bin" / name


def check(platform, config, variant, root, temp, evidence):
    windows = platform == "windows"
    build = temp / platform / variant
    if windows:
        options = ["-G", "Visual Studio 17 2022", "-A", "x64",
                   "-DCMAKE_CONFIGURATION_TYPES=" + ";".join(CONFIGS)]
    else:
        build /= config
        options = ["-G", "Ninja", f"-DCMAKE_BUILD_TYPE={config}"]
    if platform == "macos":
        options.append("-DCMAKE_OSX_ARCHITECTURES=x86_64;arm64")
    elif platform == "ios":
        options.extend([f"-DCMAKE_TOOLCHAIN_FILE={root / 'CMake/iOS.cmake'}", "-DIOS_PLATFORM=OS",
                        "-DIOS_DEPLOYMENT_TARGET=13.0"])
    elif platform == "android":
        ndk = Path(os.environ["ANDROID_NDK_LATEST_HOME"])
        options.extend([f"-DCMAKE_TOOLCHAIN_FILE={ndk / 'build/cmake/android.toolchain.cmake'}",
                        "-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=android-24"])
    if variant == "baseline":
        options.extend(["-DHAVE_C_SOURCE_PATH_FLAG=OFF", "-DHAVE_CXX_SOURCE_PATH_FLAG=OFF"])
    if variant == "force-msvc-debug":
        options.append("-DFORCE_TRIM_IN_DEBUG=ON")
    if not (build / "CMakeCache.txt").exists():
        cmake = ["emcmake", "cmake"] if platform == "wasm" else ["cmake"]
        run(*cmake, "-S", root, "-B", build, *options, "-DBUILD_TESTING=OFF",
            "-DTDUTILS_MIME_TYPE=OFF", "-DTDUTILS_USE_EXTERNAL_DEPENDENCIES=OFF",
            "-DCMAKE_DISABLE_FIND_PACKAGE_OpenSSL=ON")
    run("cmake", "--build", build, "--config", config, "--target", "path_test", "--parallel", "4")
    output = build / "tdutils/path-test"
    if windows:
        exe = output / config / "path_test.exe"
    else:
        exe = output / ("path_test.wasm" if platform == "wasm" else "path_test")
    artifacts = evidence / platform / config / variant
    mapped = variant == "force-msvc-debug" or (
        variant == "patched" and (not windows or config not in DEBUG_CONFIGS)
    )
    with_tdutils = config == ("MinSizeRel" if platform == "wasm" else "Release")
    before, after = inspect(exe, artifacts, root, platform, mapped, with_tdutils)
    debug = "—"
    if config in DEBUG_CONFIGS and platform in ("linux", "macos", "windows"):
        debug = inspect_debug(exe, build, root, platform, artifacts, mapped)
    return f"| {platform} | {config} | {variant} | {before} | {after} | {debug} |\n"


def check_tdutils_tests(variant, root, temp, evidence):
    build = temp / "test-tdutils" / variant
    options = ["-DHAVE_C_SOURCE_PATH_FLAG=OFF", "-DHAVE_CXX_SOURCE_PATH_FLAG=OFF"] if variant == "baseline" else []
    run("cmake", "-S", root, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", *options)
    run("cmake", "--build", build, "--target", "test-tdutils", "--parallel", "4")
    executable = build / "test/test-tdutils"
    directory = evidence / "test-tdutils" / variant
    directory.mkdir(parents=True, exist_ok=True)
    stripped = directory / executable.name
    shutil.copy2(executable, stripped)
    before, _ = source_paths(executable, root)
    run("strip", "--strip-all", stripped)
    after, examples = source_paths(stripped, root)
    print(f"test-tdutils ({variant}): {before} checkout paths before strip, {after} after strip", flush=True)
    for example in examples[:5]:
        print(f"  {example}", flush=True)
    relative = b"tdutils/td/utils/asyncfilelog.cpp\0"
    logging = (root.as_posix().lower() + "/").encode() + relative if variant == "baseline" else relative
    assert logging in stripped.read_bytes().lower(), "test-tdutils lost the logging source path"
    assert (after == 0) == (variant == "patched"), "unexpected checkout paths in stripped test-tdutils"
    return f"| test-tdutils | Release | {variant} | {before} | {after} | — |\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("linux", "apple", "macos", "ios", "windows", "android", "wasm"))
    parser.add_argument("--configs", nargs="+", choices=CONFIGS, default=CONFIGS)
    parser.add_argument("--tdutils-tests", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    temp = Path(os.environ["RUNNER_TEMP"])
    evidence = temp / "td-path-evidence"
    evidence.mkdir(exist_ok=True)
    platforms = ("macos", "ios") if args.platform == "apple" else (args.platform,)
    rows = [
        "| Platform | Configuration | Build | Checkout paths before strip | Checkout paths after strip | Debug source paths |\n",
        "| --- | --- | --- | ---: | ---: | --- |\n",
    ]
    cmake = root / "tdutils/CMakeLists.txt"
    original = cmake.read_bytes()
    try:
        with cmake.open("ab") as file:
            file.write(f'\nadd_subdirectory("${{TDLib_SOURCE_DIR}}/{FIXTURE}" path-test)\n'.encode())
        for platform in platforms:
            for config in args.configs:
                variants = ["baseline", "patched"]
                if platform == "windows" and config in DEBUG_CONFIGS:
                    variants.append("force-msvc-debug")
                for variant in variants:
                    print(f"\n{platform} {config}: {variant}", flush=True)
                    rows.append(check(platform, config, variant, root, temp, evidence))
        if args.tdutils_tests:
            for variant in ("baseline", "patched"):
                rows.append(check_tdutils_tests(variant, root, temp, evidence))
    finally:
        cmake.write_bytes(original)
        report = ("The baseline disables the two compiler flag checks. Both builds use "
                  "the same source tree, compiler and configuration. The executable scan counts "
                  "the absolute checkout prefix in ASCII and UTF-16LE. Release (MinSizeRel for WebAssembly) builds "
                  "also link TDLib's tdutils and check the path from logging.cpp.\n\n" + "".join(rows))
        (evidence / "results.md").write_text(report, encoding="utf-8")
        if "GITHUB_STEP_SUMMARY" in os.environ:
            Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
