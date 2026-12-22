import argparse
import os
from pathlib import Path
import subprocess
import tempfile


def run(*args):
    print('+', ' '.join(map(str, args)), flush=True)
    subprocess.run(args, check=True)


def expect_source(archive, filename, root, remapped, debug_info):
    contents = archive.read_bytes().replace(b'\\', b'/').lower()
    checkout = (root.as_posix().lower() + '/').encode()
    filename = filename.lower().encode()
    marker = b'td_source_path:' if 'path_probe' in archive.name else b''
    if remapped:
        assert marker + filename + b'\0' in contents, f'{archive}: relative source path missing: {filename}'
        if debug_info:
            assert checkout in contents, f'{archive}: original path missing from debug information'
        else:
            assert checkout not in contents, f'{archive}: absolute checkout path still present'
    else:
        assert marker + checkout + filename + b'\0' in contents, f'{archive}: original source path missing: {filename}'
    print(f'Checked {archive.name}: {filename.decode()}', flush=True)


def check(args, root, base, platform, config):
    windows = platform == 'windows'
    multi_config = windows or args.multi_config
    build = base / (platform if multi_config else f'{platform}-{config}')
    if windows:
        generator = ['-G', 'Visual Studio 17 2022', '-A', 'x64']
    elif args.multi_config:
        generator = ['-G', 'Ninja Multi-Config']
    else:
        generator = ['-G', 'Ninja']
    platform_args = []
    if platform == 'macos':
        platform_args = ['-DCMAKE_OSX_ARCHITECTURES=x86_64;arm64']
    if platform == 'ios':
        platform_args = [f'-DCMAKE_TOOLCHAIN_FILE={root / "CMake/iOS.cmake"}', '-DIOS_PLATFORM=OS']
    if not (build / 'CMakeCache.txt').is_file():
        configs = ';'.join(args.configs)
        build_type = f'-DCMAKE_CONFIGURATION_TYPES={configs}' if multi_config else f'-DCMAKE_BUILD_TYPE={config}'
        run('cmake', '-S', root, '-B', build, *generator, *platform_args,
            build_type, '-DBUILD_TESTING=OFF', '-DTDUTILS_MIME_TYPE=OFF',
            '-DTDUTILS_USE_EXTERNAL_DEPENDENCIES=OFF', '-DCMAKE_DISABLE_FIND_PACKAGE_OpenSSL=ON')
    targets = ['td_c_path_probe', 'td_cxx_path_probe']
    if config == 'Release':
        targets.append('tdutils')
    run('cmake', '--build', build, '--config', config, '--target', *targets, '--parallel', '4')
    output = build / 'tdutils'
    if multi_config:
        output /= config
    prefix, extension = ('', '.lib') if windows else ('lib', '.a')
    remapped = config in ('Release', 'MinSizeRel') or (config == 'RelWithDebInfo' and not windows)
    for target, filename in [('td_c_path_probe', 'path_probe.c'), ('td_cxx_path_probe', 'path_probe.cpp'),
                             ('tdutils', 'td/utils/logging.cpp')]:
        if target not in targets:
            continue
        archive = output / (prefix + target + extension)
        if target == 'tdutils' and platform in ('macos', 'ios'):
            run('xcrun', 'lipo', '-archs', archive)
        expect_source(archive, 'tdutils/' + filename, root, remapped, config == 'RelWithDebInfo')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('platform', choices=['macos', 'ios', 'windows', 'linux'], nargs='+')
    parser.add_argument('--multi-config', action='store_true')
    parser.add_argument('--configs', nargs='+', default=['Release', 'Debug'])
    args = parser.parse_args()
    root = args.source.resolve()
    cmake = root / 'tdutils/CMakeLists.txt'
    original = cmake.read_bytes()
    c_probe = root / 'tdutils/path_probe.c'
    cxx_probe = root / 'tdutils/path_probe.cpp'
    assert not c_probe.exists() and not cxx_probe.exists()
    probe_source = 'const char *td_path_probe(void) { return "td_source_path:" __FILE__; }\n'
    try:
        c_probe.write_text(probe_source)
        cxx_probe.write_text(probe_source)
        with cmake.open('ab') as config:
            config.write(b'''
add_library(td_c_path_probe STATIC path_probe.c)
add_library(td_cxx_path_probe STATIC path_probe.cpp)
if (MSVC)
  target_compile_options(td_c_path_probe PRIVATE /FC)
  target_compile_options(td_cxx_path_probe PRIVATE /FC)
endif()
''')
        with tempfile.TemporaryDirectory(prefix='td-release-paths-', dir=os.environ.get('RUNNER_TEMP')) as directory:
            for platform in args.platform:
                for config in args.configs:
                    check(args, root, Path(directory), platform, config)
    finally:
        cmake.write_bytes(original)
        c_probe.unlink(missing_ok=True)
        cxx_probe.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
